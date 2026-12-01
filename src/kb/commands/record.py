"""Add and supersede immutable source records inside curation batches."""

import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from kb import (
    args,
    articles,
    dates,
    git,
    locators,
    lock,
    model,
    observation,
    scratch,
    secrets,
    snapshot,
    source_records,
)
from kb.args import Spec
from kb.commands import curate
from kb.content_paths import fixed_directory
from kb.context import load
from kb.errors import KbError

WHO = "record"
ADD_SPEC = Spec(
    usage="record add --title T --date YYYY-MM-DD --origin TEXT [--file PATH | -]",
    summary=(
        "Add a dated source record under sources/ inside an open curation batch. "
        "Read the body from --file PATH or standard input (the default)."
    ),
    valued=frozenset({"--title", "--date", "--origin", "--file"}),
)
SUPERSEDE_SPEC = Spec(
    usage="record supersede OLD NEW",
    summary=(
        "Mark OLD as superseded by a new source record NEW in the same curation batch. "
        "The records remain unchanged after the batch is committed."
    ),
)
SPEC = Spec(
    usage="record {add,supersede} ...",
    summary="Add and supersede immutable source records in a curation batch.",
)


def run(words: Sequence[str]) -> int:
    """Dispatch source record commands."""
    if not words or words[0] in args.HELP_FLAGS:
        sys.stdout.write(SPEC.help_text())
        return 0
    command, *arguments = words
    if command == "add":
        return _run_add(arguments)
    if command == "supersede":
        return _run_supersede(arguments)
    raise KbError(f"Unknown record command: {command}")


def _run_add(words: Sequence[str]) -> int:
    parsed = args.parse(ADD_SPEC, words)
    if parsed.help:
        sys.stdout.write(ADD_SPEC.help_text())
        return 0
    if parsed.words not in ([], ["-"]) or (parsed.words and "--file" in parsed.values):
        raise ADD_SPEC.usage_error()
    title = parsed.values.get("--title")
    record_date = parsed.values.get("--date")
    origin = parsed.values.get("--origin")
    if title is None or record_date is None or origin is None:
        raise ADD_SPEC.usage_error()
    parsed_date = dates.parse_date(record_date)
    if parsed_date is None:
        raise KbError("record: --date must be a valid YYYY-MM-DD date")
    try:
        observation.check_title(title)
        observation.check_title(origin)
        body = _read_body(parsed.values.get("--file", "-"))
        observation.check_body(body)
    except observation.InvalidArgument:
        raise ADD_SPEC.usage_error() from None
    except UnicodeDecodeError as error:
        raise KbError(f"record: input is not UTF-8: {error.reason}") from error
    except OSError as error:
        raise KbError(f"record: cannot read input: {error}") from error
    return _locked(
        lambda root, git_directory: _add(
            root, git_directory, title, parsed_date.isoformat(), origin, body
        )
    )


def _run_supersede(words: Sequence[str]) -> int:
    parsed = args.parse(SUPERSEDE_SPEC, words)
    if parsed.help:
        sys.stdout.write(SUPERSEDE_SPEC.help_text())
        return 0
    if parsed.values or parsed.switches or len(parsed.words) != 2:
        raise SUPERSEDE_SPEC.usage_error()
    old_word, new_word = parsed.words
    return _locked(lambda root, directory: _supersede(root, directory, old_word, new_word))


def _read_body(file_word: str) -> str:
    """Read UTF-8 text from a named file or stdin, normalizing CRLF like other writers."""
    data = sys.stdin.buffer.read() if file_word == "-" else Path(file_word).read_bytes()
    return observation.read_text(data)


def _locked(action: Callable[[Path, Path], str]) -> int:
    """Run a record mutation under the content repository's writer lock."""
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise SPEC.usage_error() from None
    try:
        root = load(os.environ, sys.platform, Path.home()).root
        git_directory = lock.git_dir(root, WHO)
        with lock.write_lock(git_directory, wait, lock.default_backend(sys.platform)):
            report = action(root, git_directory)
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except KbError as error:
        if str(error).startswith((WHO + ":", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError, ValueError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(report + "\n")
    return 0


def _add(
    root: Path,
    git_directory: Path,
    title: str,
    record_date: str,
    origin: str,
    body: str,
) -> str:
    """Create one source record in the open page batch without staging or committing it."""
    curate.require_open_batch(root, WHO)
    slug = locators.heading_slug(title).strip("-") or "record"
    relpath = f"sources/{record_date}-{slug}.md"
    target = _source_path(root, relpath, WHO, must_exist=False)
    if target.exists() or target.is_symlink():
        raise KbError(f"{WHO}: path already exists: {relpath}")
    _require_not_ignored(root, relpath)
    text = source_records.render(
        title, record_date, origin, dates.today(os.environ).isoformat(), body
    )
    directory = scratch.shared_directory(git_directory, WHO)
    _scan(directory, (title, record_date, origin, body))
    fixed_directory(root, "sources", command=WHO, create=True)
    temporary = scratch.create_file(directory, "record-", ".md", text.encode("utf-8"), mode=0o666)
    try:
        os.link(temporary, target)
    except FileExistsError:
        raise KbError(f"{WHO}: path already exists: {relpath}") from None
    finally:
        temporary.unlink(missing_ok=True)
    return f"Added: {relpath}"


def _supersede(root: Path, git_directory: Path, old_word: str, new_word: str) -> str:
    """Add the one permitted field to OLD and link a same-batch NEW record back to it."""
    curate.require_open_batch(root, WHO)
    old_path = _resolve_source(root, old_word)
    new_path = _resolve_source(root, new_word)
    if old_path == new_path:
        raise KbError(f"{WHO}: OLD and NEW must name different records")
    _source_path(root, old_path, WHO, must_exist=True)
    _source_path(root, new_path, WHO, must_exist=True)
    if new_path in snapshot.read_head(root, WHO).files:
        raise KbError(
            f"{WHO}: NEW must be added in the same batch; a committed record cannot gain "
            f"supersedes: {new_path}"
        )
    old_article = articles.read(root, old_path, WHO)
    new_article = articles.read(root, new_path, WHO)
    old_document = model.parse_front_matter(old_path, old_article.text)
    new_document = model.parse_front_matter(new_path, new_article.text)
    if not old_document.front_matter_closed or not new_document.front_matter_closed:
        raise KbError(f"{WHO}: both records need closed front matter")
    if "superseded_by" in old_document.front:
        raise KbError(f"{WHO}: OLD already has superseded_by: {old_path}")
    old_text = model.edit_front_matter(old_article.text, "superseded_by", new_path)
    supersedes_fields = [field for field in new_document.front_fields if field.name == "supersedes"]
    existing_supersedes = new_document.scalar("supersedes")
    if len(supersedes_fields) > 1 or any(field.block for field in supersedes_fields):
        raise KbError(f"{WHO}: NEW has an invalid supersedes field: {new_path}")
    if supersedes_fields and existing_supersedes != old_path:
        raise KbError(f"{WHO}: NEW already supersedes a different record: {new_path}")
    new_text = new_article.text
    if not supersedes_fields:
        new_text = model.edit_front_matter(new_text, "supersedes", old_path)
    directory = scratch.shared_directory(git_directory, WHO)
    _scan(directory, (old_path, new_path))
    if not source_records.only_adds_superseded_by(
        old_article.original, (old_article.bom + old_text).encode()
    ):
        raise KbError(f"{WHO}: cannot mark OLD without changing other record content: {old_path}")
    articles.write(root, git_directory, new_article, new_text, WHO)
    articles.write(root, git_directory, old_article, old_text, WHO)
    return f"Superseded: {old_path} -> {new_path}"


def _resolve_source(root: Path, word: str) -> str:
    """Resolve a content-relative source path or a filename in sources/."""
    if word.startswith("sources/"):
        relpath = word
    elif "/" not in word and "\\" not in word:
        relpath = f"sources/{word}"
    else:
        raise KbError(f"{WHO}: expected a record path under sources/: {word}")
    _source_path(root, relpath, WHO, must_exist=True)
    return relpath


def _source_path(root: Path, relpath: str, who: str, *, must_exist: bool) -> Path:
    """Validate a Markdown record path without following a source or file symlink."""
    parts = relpath.split("/")
    if (
        len(parts) < 2
        or parts[0] != "sources"
        or not relpath.endswith(".md")
        or any(not part or part.startswith(".") or part in {".", ".."} for part in parts)
        or any(character in relpath for character in "\\:#\r\n\0")
    ):
        raise KbError(f"{who}: expected a Markdown path under sources/: {relpath}")
    parent = "/".join(parts[:-1])
    fixed_directory(root, parent, command=who, create=False, optional=not must_exist)
    target = root / relpath
    if target.is_symlink():
        raise KbError(f"{who}: source record is a symlink: {relpath}")
    if must_exist and not target.is_file():
        raise KbError(f"{who}: no such source record: {relpath}")
    return target


def _require_not_ignored(root: Path, relpath: str) -> None:
    """Refuse a generated record path that Git would omit from the batch."""
    result = git.run(root, "check-ignore", "-q", "--", relpath)
    if result.returncode == 0:
        raise KbError(f"{WHO}: Git ignores the record path: {relpath}")
    if result.returncode != 1:
        raise KbError(
            f"{WHO}: cannot check whether Git ignores the record path: {result.stderr.strip()}"
        )


def _scan(directory: Path, values: Sequence[str]) -> None:
    """Check all supplied record text before a content file is created or replaced."""
    findings = secrets.findings(directory, "\n".join(values))
    if findings:
        lines = [
            f"{WHO}: refused: possible secret ({kind}) in supplied text line {line}"
            for kind, line in findings
        ]
        raise KbError("\n".join([*lines, "record: remove or redact it, then run kb record again"]))
