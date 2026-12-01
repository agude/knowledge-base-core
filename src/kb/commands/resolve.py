"""kb resolve: move one open question into resolved with its answer and destination."""

import os
import stat
import sys
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Literal

from kb import (
    args,
    commit,
    corpus,
    git,
    locators,
    lock,
    model,
    observation,
    question,
    scratch,
    secrets,
)
from kb.args import Spec
from kb.commands import curate
from kb.context import Context, load
from kb.errors import KbError
from kb.locators import parse_locator

WHO = "resolve"
OPEN = "questions/open"
RESOLVED = "questions/resolved"
SPEC = Spec(
    usage="resolve QUESTION --answer TEXT [--destination LOCATOR | --obsolete]",
    summary=(
        "Resolve one open question to an existing knowledge locator, or mark it obsolete. "
        "Commit the move outside an open curation batch. "
        "Use --answer - to read the answer from standard input."
    ),
    valued=frozenset({"--answer", "--destination"}),
    switches=frozenset({"--obsolete"}),
)


def run(words: Sequence[str]) -> int:
    """Resolve one question and print its open-to-resolved path transition."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if len(parsed.words) != 1:
        raise SPEC.usage_error()

    answer = _answer(parsed.values)
    destination = parsed.values.get("--destination")
    obsolete = "--obsolete" in parsed.switches
    if (destination is None) != obsolete:
        raise KbError(f"{WHO}: exactly one of --destination and --obsolete is required")
    wait = _wait()

    try:
        context = load(os.environ, sys.platform, Path.home())
        source_relpath = _resolve(
            context,
            parsed.words[0],
            answer,
            destination,
            obsolete,
            wait,
        )
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except KbError as error:
        if str(error).startswith((WHO + ":", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error

    destination_relpath = source_relpath.replace(f"{OPEN}/", f"{RESOLVED}/", 1)
    sys.stdout.write(f"Resolved: {source_relpath} -> {destination_relpath}\n")
    return 0


def _answer(values: dict[str, str]) -> str:
    """The required answer, read as UTF-8 stdin when its option value is a dash."""
    supplied = values.get("--answer")
    if supplied is None:
        raise SPEC.usage_error()
    try:
        answer = observation.read_text(sys.stdin.buffer.read()) if supplied == "-" else supplied
    except UnicodeDecodeError as error:
        raise KbError(f"{WHO}: standard input is not UTF-8: {error.reason}") from error
    try:
        observation.check_body(answer)
    except observation.InvalidArgument:
        raise SPEC.usage_error() from None
    return answer


def _wait() -> int:
    """The lock wait from KB_LOCK_WAIT. An invalid value is a usage error."""
    try:
        return lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise SPEC.usage_error() from None


def _resolve(
    context: Context,
    question_word: str,
    answer: str,
    destination_word: str | None,
    obsolete: bool,
    wait: int,
) -> str:
    """Validate, scan, and publish a resolved copy while holding the writer lock."""
    root = context.root
    git_directory = lock.git_dir(root, WHO)
    backend = lock.default_backend(sys.platform)
    with lock.write_lock(git_directory, wait, backend):
        source_relpath = _question_path(root, question_word)
        source = root / source_relpath
        try:
            original_bytes = source.read_bytes()
            original_text = original_bytes.decode("utf-8")
        except UnicodeDecodeError as error:
            raise KbError(f"{WHO}: question is not valid UTF-8: {error.reason}") from error

        canonical_destination = (
            None if obsolete else _destination_locator(root, destination_word or "")
        )
        resolution: Literal["answered", "obsolete"] = "obsolete" if obsolete else "answered"
        try:
            rendered = question.render_resolution(
                original_text,
                resolution,
                answer,
                canonical_destination,
                context.today,
            )
        except model.FrontMatterEditError as error:
            raise KbError(f"{WHO}: unsafe question front matter: {error}") from error

        target_relpath = source_relpath.replace(f"{OPEN}/", f"{RESOLVED}/", 1)
        target = root / target_relpath
        if target.exists() or target.is_symlink():
            raise KbError(f"{WHO}: resolved copy already exists: {target_relpath}")

        scan_directory = scratch.shared_directory(git_directory, WHO)
        found = secrets.findings(
            scan_directory, question.resolution_scan_text(answer, canonical_destination)
        )
        if found:
            raise KbError("\n".join(question.resolution_refusal_lines(found)))

        paths = (source_relpath, target_relpath)
        commit_state = None if curate.has_open_batch(root) else _save_commit_state(root, paths)
        mode = stat.S_IMODE(source.stat().st_mode)
        _publish(
            root, git_directory, source, target, original_bytes, rendered.encode("utf-8"), mode
        )
        if commit_state is not None:
            previous_head, commit_paths = commit_state
            _commit_resolution(
                root,
                previous_head,
                commit_paths,
                lambda: _restore_question(scan_directory, source, target, original_bytes, mode),
            )
        return source_relpath


def _save_commit_state(root: Path, paths: tuple[str, str]) -> tuple[str | None, tuple[str, ...]]:
    """Check that both paths are unstaged and omit an untracked source from the commit."""
    previous_head, error = commit.read_head(root, allow_unborn=True)
    if error is not None:
        raise KbError(f"{WHO}: cannot save commit state: {error}")
    if _has_staged_changes(root, paths):
        raise KbError(f"{WHO}: question paths have staged changes")
    source, target = paths
    tracked = git.run(root, "--literal-pathspecs", "ls-files", "-z", "--", source)
    if tracked.returncode != 0:
        raise KbError(
            f"{WHO}: cannot inspect the open question in the index: {tracked.stderr.strip()}"
        )
    return previous_head, paths if tracked.stdout else (target,)


def _has_staged_changes(root: Path, paths: Sequence[str]) -> bool:
    result = git.run(root, "--literal-pathspecs", "diff", "--cached", "--quiet", "--", *paths)
    if result.returncode not in (0, 1):
        raise KbError(f"{WHO}: cannot inspect the index: {result.stderr.strip()}")
    return result.returncode == 1


def _commit_resolution(
    root: Path, previous_head: str | None, paths: Sequence[str], restore: Callable[[], None]
) -> None:
    """Commit the move and roll it back when the prior HEAD still holds."""
    subject = "Resolve question"
    reported: str | None = None
    staged_tree: str | None = None
    try:
        staged = git.run(root, "--literal-pathspecs", "add", "--all", "--", *paths)
        if staged.returncode != 0:
            raise KbError(f"{WHO}: commit failed: {staged.stderr.strip()}")
        tree = git.run(root, "write-tree")
        if tree.returncode != 0:
            raise KbError(f"{WHO}: commit failed: {tree.stderr.strip()}")
        staged_tree = tree.stdout.strip()
        result = git.run(root, "--literal-pathspecs", "commit", "-q", "-m", subject, "--", *paths)
        if result.returncode != 0:
            reported = (result.stderr or result.stdout).rstrip("\n")
            raise KbError(f"{WHO}: commit failed: {reported}")
    except BaseException as error:
        inspection = commit.inspect(
            lambda: _inspect_resolution(root, previous_head, subject, paths, staged_tree)
        )
        if inspection.outcome == "committed":
            if reported is not None:
                sys.stderr.write(f"{WHO}: warning: {commit.committed_with_error(reported)}\n")
                return
            raise
        if inspection.outcome == "unknown":
            message = commit.uncertain_message(
                WHO, ", ".join(paths), "question files and index", inspection.detail
            )
            raise KbError(message) from error
        if _has_staged_changes(root, paths):
            detail = commit.unstage(root, paths, method="reset")
            if detail is not None:
                raise KbError(commit.rollback_failed(WHO, paths, detail)) from error
        restore()
        raise


def _inspect_resolution(
    root: Path,
    previous_head: str | None,
    subject: str,
    paths: Sequence[str],
    staged_tree: str | None,
) -> commit.Inspection:
    inspection = commit.identify(root, previous_head, subject, allow_unborn=previous_head is None)
    if inspection.outcome != "committed":
        return inspection
    assert inspection.head is not None
    if staged_tree is not None:
        difference = git.run(
            root,
            "--literal-pathspecs",
            "diff",
            "--quiet",
            staged_tree,
            inspection.head,
            "--",
            *paths,
        )
        if difference.returncode == 0:
            return inspection
    return commit.Inspection("unknown", None, "the new commit differs from the staged resolution")


def _question_path(root: Path, word: str) -> str:
    """Resolve QUESTION to one Markdown file directly under questions/open/."""
    locator = parse_locator(word)
    if locator.fragment is not None:
        raise KbError(f"{WHO}: QUESTION must not include a fragment: {word}")
    relpath = corpus.resolve_path(root, locator.path, WHO)
    if relpath is None:
        raise KbError(f'{WHO}: no question matches "{locator.path}"')
    if not relpath.startswith(f"{OPEN}/") or not relpath.endswith(".md"):
        raise KbError(f"{WHO}: QUESTION must name a file under {OPEN}/: {relpath}")
    if not (root / relpath).is_file():
        raise KbError(f"{WHO}: QUESTION must name a file under {OPEN}/: {relpath}")
    return relpath


def _destination_locator(root: Path, word: str) -> str:
    """Resolve DESTINATION as a current kb read locator under knowledge/."""
    locator = parse_locator(word)
    relpath = corpus.resolve_path(root, locator.path, WHO)
    if relpath is None:
        raise KbError(f'{WHO}: no file matches "{locator.path}"')
    if not relpath.startswith("knowledge/"):
        raise KbError(f"{WHO}: destination must resolve under knowledge/: {relpath}")
    path = root / relpath
    if path.is_dir():
        raise KbError(f"{WHO}: destination must name a file: {relpath}")
    if not path.is_file():
        raise KbError(f'{WHO}: no file matches "{locator.path}"')
    document = corpus.read_document(root, relpath)
    if locator.fragment is None:
        return relpath
    if locators.select(document, locator.fragment) is None:
        listing = [f"  {line}" for line in locators.outline(document)]
        detail = "\n".join(
            [f"{WHO}: {relpath} has no section {locator.fragment}. Its locators:", *listing]
        )
        raise KbError(detail)
    return f"{relpath}#{locator.fragment}"


def _publish(
    root: Path,
    git: Path,
    source: Path,
    target: Path,
    original: bytes,
    rendered: bytes,
    mode: int,
) -> None:
    """Atomically publish the resolved file and restore the open file on failure."""
    scratch_directory = scratch.shared_directory(git, WHO)
    root_resolved = root.resolve()
    if not target.parent.resolve().is_relative_to(root_resolved):
        raise KbError(f"{WHO}: resolved question path escapes the content repository")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.resolve().is_relative_to(root_resolved):
        raise KbError(f"{WHO}: resolved question path escapes the content repository")
    if target.exists() or target.is_symlink():
        raise KbError(f"{WHO}: resolved copy already exists: {target.relative_to(root).as_posix()}")

    temporary = scratch.create_file(scratch_directory, "resolve-", ".md", rendered)
    published = False
    publication_attempted = False
    try:
        temporary.chmod(mode)
        publication_attempted = True
        try:
            os.link(temporary, target)
        except FileExistsError as error:
            relpath = target.relative_to(root).as_posix()
            raise KbError(f"{WHO}: resolved copy already exists: {relpath}") from error
        published = True
        source.unlink()
    except BaseException:
        ours = published
        if publication_attempted and not ours and not target.is_symlink():
            with suppress(OSError):
                ours = temporary.samefile(target)
        if ours:
            _restore_question(scratch_directory, source, target, original, mode)
        raise
    finally:
        temporary.unlink(missing_ok=True)


def _restore_question(
    scratch_directory: Path, source: Path, target: Path, original: bytes, mode: int
) -> None:
    """Restore the original open question before removing the resolved copy."""
    restore: Path | None = None
    try:
        if not source.is_file() or source.read_bytes() != original:
            restore = scratch.create_file(scratch_directory, "resolve-restore-", ".md", original)
            restore.chmod(mode)
            restore.replace(source)
        target.unlink(missing_ok=True)
    except BaseException as error:
        raise KbError(
            f"{WHO}: rollback failed; inspect both question files and {scratch_directory}"
        ) from error
    finally:
        if restore is not None:
            restore.unlink(missing_ok=True)
