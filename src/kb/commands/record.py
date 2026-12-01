"""Add and supersede immutable source records inside curation batches."""

import os
import sys
from collections.abc import Sequence
from dataclasses import replace
from itertools import count
from pathlib import Path

from kb import (
    args,
    articles,
    commit,
    dates,
    git,
    model,
    observation,
    secrets,
    source_records,
)
from kb.args import Spec
from kb.commands import curate, writer
from kb.errors import KbError

WHO = "record"
SOURCE_ROOT = "sources"
BODY_LIMIT = 2_000_000
ADD_SPEC = Spec(
    usage="record add --title T --date YYYY-MM-DD --origin TEXT [--slug SLUG] [--file PATH | -]",
    summary=(
        "Add a dated source record under sources/ inside an open curation batch. "
        "Read up to 2 MB from --file PATH or standard input (the default)."
    ),
    valued=frozenset({"--title", "--date", "--origin", "--file", "--slug"}),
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
    today = dates.today(os.environ)
    if (parsed_date - today).days > 1:
        raise KbError(f"{WHO}: --date must be today or earlier, with up to one day of leeway")
    override = parsed.values.get("--slug")
    if override is not None and override != source_records.slug(override):
        raise KbError(f"{WHO}: --slug must be a filename slug of at most 100 UTF-8 bytes")
    with writer.repository(ADD_SPEC, WHO) as target:
        batch = curate.require_open_batch(target.root, WHO)
        try:
            observation.check_title(title)
            observation.check_title(origin, name="--origin")
            title = title.strip()
            body = _read_body(parsed.values.get("--file", "-"))
            observation.check_body(body)
        except observation.InvalidArgument as error:
            raise KbError(f"{WHO}: {error}") from None
        except UnicodeDecodeError as error:
            raise KbError(f"{WHO}: input is not UTF-8: {error.reason}") from error
        except OSError as error:
            raise KbError(f"{WHO}: cannot read input: {error}") from error

        _scan(target.directory, "\n".join((title, record_date, origin, override or "")), "metadata")
        _scan(target.directory, body, "body")
        with target.locked():
            if curate.require_open_batch(target.root, WHO).id != batch.id:
                raise KbError(f"{WHO}: the open batch changed while reading the record")
            relpath = _new_path(target.root, parsed_date.isoformat(), title, override)
            _require_not_ignored(target.root, relpath)
            text = source_records.render(title, record_date, origin, today.isoformat(), body)
            try:
                articles.create(
                    target.root, target.directory, relpath, text, WHO, directory=SOURCE_ROOT
                )
            except FileExistsError:
                raise KbError(f"{WHO}: path already exists: {relpath}") from None
    sys.stdout.write(f"Added: {relpath}\n")
    return 0


def _run_supersede(words: Sequence[str]) -> int:
    parsed = args.parse(SUPERSEDE_SPEC, words)
    if parsed.help:
        sys.stdout.write(SUPERSEDE_SPEC.help_text())
        return 0
    if parsed.values or parsed.switches or len(parsed.words) != 2:
        raise SUPERSEDE_SPEC.usage_error()
    old_word, new_word = parsed.words
    return writer.run_locked(
        SUPERSEDE_SPEC, WHO, lambda root, directory: _supersede(root, directory, old_word, new_word)
    )


def _read_body(file_word: str) -> str:
    """Read UTF-8 text from a named file or stdin, normalizing CRLF like other writers."""
    if file_word == "-":
        data = sys.stdin.buffer.read(BODY_LIMIT + 1)
    else:
        with Path(file_word).open("rb") as file:
            data = file.read(BODY_LIMIT + 1)
    if len(data) > BODY_LIMIT:
        raise KbError(f"{WHO}: body exceeds the 2 MB limit ({BODY_LIMIT:,} bytes)")
    return observation.read_text(data)


def _new_path(root: Path, record_date: str, title: str, override: str | None) -> str:
    """Select the next available path for an automatically named record."""
    slug = override if override is not None else source_records.slug(title)
    for number in count(1):
        suffix = "" if number == 1 else f"-{number}"
        relpath = f"sources/{record_date}-{slug}{suffix}.md"
        target = articles.page_path(root, relpath, WHO, SOURCE_ROOT)
        if not target.exists():
            return relpath
        if override is not None:
            raise KbError(f"{WHO}: path already exists: {relpath}")
    raise AssertionError("record collision search exhausted")


def _supersede(root: Path, git_directory: Path, old_word: str, new_word: str) -> str:
    """Add the one permitted field to OLD and link a same-batch NEW record back to it."""
    curate.require_open_batch(root, WHO)
    old_path = _resolve_source(root, old_word)
    new_path = _resolve_source(root, new_word)
    if old_path == new_path:
        raise KbError(f"{WHO}: OLD and NEW must name different records")
    if _in_head(root, new_path):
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
    if source_records.record_link(old_document, "supersedes") == new_path:
        raise KbError(f"{WHO}: OLD already supersedes NEW: {old_path} -> {new_path}")
    if "superseded_by" in old_document.front:
        raise KbError(f"{WHO}: OLD already has superseded_by: {old_path}")
    # A chain from NEW can only start if NEW already has a replacement.
    if "superseded_by" in new_document.front:
        raise KbError(f"{WHO}: NEW already has superseded_by: {new_path}")
    old_text = model.edit_front_matter(old_article.text, "superseded_by", new_path)
    new_text = new_article.text
    if "supersedes" in new_document.front:
        existing_supersedes = source_records.record_link(new_document, "supersedes")
        if existing_supersedes is None:
            raise KbError(f"{WHO}: NEW has an invalid supersedes field: {new_path}")
        if existing_supersedes != old_path:
            raise KbError(f"{WHO}: NEW already supersedes a different record: {new_path}")
    else:
        new_text = model.edit_front_matter(new_text, "supersedes", old_path)
    _scan(git_directory, f"{old_path}\n{new_path}", "metadata")
    if not source_records.only_adds_superseded_by(
        old_article.original, (old_article.bom + old_text).encode()
    ):
        raise KbError(f"{WHO}: cannot mark OLD without changing other record content: {old_path}")
    articles.write(root, git_directory, old_article, old_text, WHO)
    try:
        articles.write(root, git_directory, new_article, new_text, WHO)
    except OSError:
        if (root / new_path).read_bytes() == new_article.original:
            edited = replace(old_article, original=(old_article.bom + old_text).encode())
            articles.write(root, git_directory, edited, old_article.text, WHO)
        raise
    return f"Superseded: {old_path} -> {new_path}"


def _resolve_source(root: Path, word: str) -> str:
    """Resolve a content-relative source path or a filename in sources/."""
    if word.startswith("sources/"):
        relpath = word
    elif "/" not in word and "\\" not in word:
        relpath = f"sources/{word}"
    else:
        raise KbError(f"{WHO}: expected a record path under sources/: {word}")
    if not source_records.is_link_path(relpath):
        raise KbError(f"{WHO}: expected a record path under sources/: {word}")
    target = articles.page_path(root, relpath, WHO, SOURCE_ROOT)
    if not target.is_file():
        raise KbError(f"{WHO}: no such source record: {relpath}")
    return relpath


def _in_head(root: Path, path: str) -> bool:
    """Inspect only the named path in HEAD, without loading any blobs."""
    head, error = commit.read_head(root, allow_unborn=True)
    if error is not None:
        raise KbError(f"{WHO}: cannot inspect HEAD: {error}")
    if head is None:
        return False
    entry = git.run(root, "--literal-pathspecs", "ls-tree", "-z", head, "--", path)
    if entry.returncode:
        raise KbError(f"{WHO}: cannot inspect {path} in HEAD: {entry.stderr.strip()}")
    return bool(entry.stdout)


def _require_not_ignored(root: Path, relpath: str) -> None:
    """Refuse a generated record path that Git would omit from the batch."""
    result = git.run(root, "check-ignore", "-q", "--", relpath)
    if result.returncode == 0:
        raise KbError(f"{WHO}: Git ignores the record path: {relpath}")
    if result.returncode != 1:
        raise KbError(
            f"{WHO}: cannot check whether Git ignores the record path: {result.stderr.strip()}"
        )


def _scan(directory: Path, text: str, field: str) -> None:
    findings = secrets.supplied_findings(directory, WHO, text)
    if findings:
        lines = [
            f"{WHO}: refused: {finding}" for finding in secrets.format_findings(findings, field)
        ]
        raise KbError("\n".join([*lines, "record: remove or redact it, then run kb record again"]))
