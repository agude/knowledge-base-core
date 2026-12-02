"""kb resolve: move one open question into resolved with its answer and destination."""

import os
import stat
import sys
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from kb import (
    args,
    commit,
    corpus,
    git,
    git_paths,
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
DEFAULT_REJECTION_TEXT = "Rejected during proposal review."
SPEC = Spec(
    usage=(
        "resolve QUESTION [--answer TEXT --destination LOCATOR | --answer TEXT --obsolete | "
        "--obsolete | --applied TEXT]"
    ),
    summary=(
        "Resolve a gap or conflict to a knowledge locator, mark a question obsolete, or record "
        "an applied proposal. Proposals use --applied TEXT or --answer TEXT --obsolete. "
        "Use --answer - or --applied - to read text from standard input."
    ),
    valued=frozenset({"--answer", "--destination", "--applied"}),
    switches=frozenset({"--obsolete"}),
)


@dataclass(frozen=True)
class ResolutionCommit:
    previous_head: str | None
    source: str
    target: commit.NewFile
    paths: tuple[str, ...]


def run(words: Sequence[str]) -> int:
    """Resolve one question and print its open-to-resolved path transition."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if len(parsed.words) != 1:
        raise SPEC.usage_error()

    answer = _text_option(parsed.values, "--answer")
    applied = _text_option(parsed.values, "--applied")
    destination = parsed.values.get("--destination")
    obsolete = "--obsolete" in parsed.switches
    if applied is not None and (answer is not None or destination is not None or obsolete):
        raise KbError(
            f"{WHO}: --applied cannot be combined with --answer, --destination, or --obsolete"
        )
    if applied is None and (destination is None) != obsolete:
        raise KbError(f"{WHO}: exactly one of --destination and --obsolete is required")
    wait = _wait()

    try:
        context = load(os.environ, sys.platform, Path.home())
        source_relpath, run_id = _resolve(
            context,
            parsed.words[0],
            answer,
            destination,
            obsolete,
            wait,
            applied,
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
    if run_id is not None:
        sys.stdout.write(f"Not committed: kb curate finish {run_id} will include it.\n")
    return 0


def _text_option(values: dict[str, str], option: str) -> str | None:
    """Read an optional answer or applied note, using stdin for a dash value."""
    supplied = values.get(option)
    if supplied is None:
        return None
    try:
        answer = observation.read_text(sys.stdin.buffer.read()) if supplied == "-" else supplied
    except UnicodeDecodeError as error:
        raise KbError(f"{WHO}: standard input for {option} is not UTF-8: {error.reason}") from error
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
    answer: str | None,
    destination_word: str | None,
    obsolete: bool,
    wait: int,
    applied: str | None = None,
) -> tuple[str, str | None]:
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

        document = model.parse_front_matter(source_relpath, original_text)
        is_proposal = question.kind(document) == "proposal"
        canonical_destination: str | None = None
        if is_proposal:
            if destination_word is not None:
                raise KbError(f"{WHO}: proposals do not accept --destination")
            if applied is not None:
                resolution: Literal["answered", "obsolete", "applied"] = "applied"
                resolution_text = applied
            elif obsolete:
                resolution = "obsolete"
                resolution_text = answer if answer is not None else DEFAULT_REJECTION_TEXT
            else:
                raise KbError(f"{WHO}: proposals use --applied TEXT or --answer TEXT --obsolete")
        else:
            if applied is not None:
                raise KbError(f"{WHO}: --applied is only valid for proposals")
            if answer is None:
                if obsolete:
                    raise KbError(
                        f"{WHO}: --obsolete for gaps and conflicts requires --answer TEXT"
                    )
                raise SPEC.usage_error()
            canonical_destination = (
                None if obsolete else _destination_locator(root, destination_word or "")
            )
            resolution = "obsolete" if obsolete else "answered"
            resolution_text = answer
        try:
            rendered = question.render_resolution(
                original_text,
                resolution,
                resolution_text,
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
            scan_directory, question.resolution_scan_text(resolution_text, canonical_destination)
        )
        if found:
            raise KbError("\n".join(question.resolution_refusal_lines(found)))

        paths = (source_relpath, target_relpath)
        rendered_bytes = rendered.encode("utf-8")
        batch = curate.read_open_batch(root)
        if batch is not None and batch.pages:
            raise KbError(f"{WHO}: finish the page batch {batch.id} before resolving a question")
        run_id = None if batch is None else batch.id
        commit_state = None
        if run_id is None:
            commit_state = _save_commit_state(root, paths, rendered_bytes)
            if canonical_destination is not None:
                _require_committed_destination(
                    root, commit_state.previous_head, canonical_destination
                )
        mode = stat.S_IMODE(source.stat().st_mode)
        _publish(root, git_directory, source, target, original_bytes, rendered_bytes, mode)
        if commit_state is not None:
            _commit_resolution(
                root,
                commit_state,
                lambda: _restore_question(scan_directory, source, target, original_bytes, mode),
            )
        return source_relpath, run_id


def _save_commit_state(root: Path, paths: tuple[str, str], rendered: bytes) -> ResolutionCommit:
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
    prefix = git_paths.repository_prefix(root, WHO)
    new_file = commit.NewFile(target, git_paths.to_repository_path(target, prefix), rendered)
    return ResolutionCommit(previous_head, source, new_file, paths if tracked.stdout else (target,))


def _require_committed_destination(root: Path, head: str | None, locator: str) -> None:
    """Require the destination article in HEAD and clean in the index and worktree."""
    path, _, _ = locator.partition("#")
    refusal = (
        f"{WHO}: destination article must exist in HEAD with no uncommitted changes: {path}. "
        "Commit or finish the article first."
    )
    if head is None:
        raise KbError(refusal)
    entry = git.run(root, "--literal-pathspecs", "ls-tree", "-z", head, "--", path)
    if entry.returncode != 0:
        raise KbError(f"{WHO}: cannot inspect destination in HEAD: {entry.stderr.strip()}")
    if not entry.stdout:
        raise KbError(refusal)
    status = git.run(
        root, "--literal-pathspecs", "status", "--porcelain=v1", "-z", "--no-renames", "--", path
    )
    if status.returncode != 0:
        raise KbError(f"{WHO}: cannot inspect destination status: {status.stderr.strip()}")
    if status.stdout:
        raise KbError(refusal)


def _has_staged_changes(root: Path, paths: Sequence[str]) -> bool:
    result = git.run(root, "--literal-pathspecs", "diff", "--cached", "--quiet", "--", *paths)
    if result.returncode not in (0, 1):
        raise KbError(f"{WHO}: cannot inspect the index: {result.stderr.strip()}")
    return result.returncode == 1


def _commit_resolution(root: Path, state: ResolutionCommit, restore: Callable[[], None]) -> None:
    """Commit the move and roll it back when the prior HEAD still holds."""
    subject = "Resolve question"
    paths = state.paths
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
        inspection = commit.inspect(lambda: _inspect_resolution(root, state, subject, staged_tree))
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
        try:
            detail = commit.unstage(root, paths, method="reset")
            if detail is None:
                restore()
        except BaseException as rollback_error:
            detail = str(rollback_error) or "cleanup was interrupted"
        if detail is not None:
            raise KbError(commit.rollback_failed(WHO, paths, detail)) from error
        raise


def _inspect_resolution(
    root: Path,
    state: ResolutionCommit,
    subject: str,
    staged_tree: str | None,
) -> commit.Inspection:
    previous_head = state.previous_head
    inspection = commit.identify(root, previous_head, subject, allow_unborn=previous_head is None)
    if inspection.outcome != "committed":
        return inspection
    assert inspection.head is not None
    paths = (state.source, state.target.path)
    if (
        staged_tree is None
        or git.run(
            root,
            "--literal-pathspecs",
            "diff",
            "--quiet",
            staged_tree,
            inspection.head,
            "--",
            *paths,
        ).returncode
        != 0
    ):
        return commit.Inspection(
            "unknown", None, "the new commit differs from the staged resolution"
        )
    if _has_staged_changes(root, paths):
        return commit.Inspection("unknown", None, "the index differs from the committed resolution")
    indexed = git.run(root, "--literal-pathspecs", "ls-files", "-z", "--", state.source)
    if indexed.returncode != 0:
        return commit.Inspection("unknown", None, "cannot inspect the open question in the index")
    if indexed.stdout or os.path.lexists(root / state.source):
        return commit.Inspection("unknown", None, "the open question still exists")
    worktree = git.run(
        root, "--literal-pathspecs", "diff", "--quiet", "--no-ext-diff", "--", *paths
    )
    if worktree.returncode != 0:
        return commit.Inspection(
            "unknown", None, "the worktree differs from the committed resolution"
        )
    return commit.prove_new_files(root, inspection, (state.target,))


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
