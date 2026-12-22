"""Checked writes shared by batch publication and individual deliveries."""

import os
import stat
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from kb import commit, curation, git, git_paths, git_status, publish, scratch, secrets
from kb.errors import KbError

BATCHES = publish.BATCHES
MAX_REPORT_ITEMS = curation.MAX_REPORT_ITEMS


@dataclass(frozen=True)
class Rewrite:
    """New content for one file of a commit, which is put back when no commit results."""

    path: str
    original: bytes
    replacement: bytes


def head_commit(root: Path, who: str = "curate") -> str:
    """The full identifier of HEAD, read without changing the repository."""
    result = git.run(root, "rev-parse", "--verify", "--quiet", "HEAD", optional_locks=False)
    commit = result.stdout.strip()
    if result.returncode != 0 or not curation.is_commit_id(commit):
        raise KbError(f"{who}: cannot read HEAD")
    return commit


def commit_set(
    root: Path,
    git_directory: Path,
    paths: Sequence[str],
    name: str,
    render: Callable[[Sequence[publish.Change]], str],
    rewrite: Rewrite | None = None,
    *,
    who: str = "curate",
) -> str:
    """Stage exactly these paths, commit them, and reconcile every failure before success.

    name labels the set in errors, such as "publication". render builds the message from the
    staged changes, where Git detects renames that the worktree status reports as a deletion
    and an addition. render can refuse the staged set by raising KbError. rewrite
    replaces one file of the set before staging, so render sees the complete staged set. The file
    is put back when no commit results. Returns the new HEAD.
    """
    unstage_failed = f"{who}: cannot unstage the {name} set; inspect Git status"
    previous_head = head_commit(root, who)
    text: Path | None = None
    commit_attempted = False
    expected_tree = ""
    subject = ""
    reported: str | None = None
    rewritten = False
    try:
        if rewrite is not None:
            if (root / rewrite.path).read_bytes() != rewrite.original:
                raise KbError(f"{who}: {rewrite.path} changed while this command ran")
            rewritten = True
            _replace_manifest_bytes(git_directory, root / rewrite.path, rewrite.replacement)
        _stage(root, git_directory, paths, name, who)
        names = _git_output(
            root,
            "diff",
            "--cached",
            "--name-only",
            "--no-renames",
            "-z",
            message="cannot read the staged set",
            who=who,
        ).split("\0")
        prefix = git_paths.repository_prefix(root, who)
        staged_names = {git_paths.to_content_path(name, prefix) for name in names if name}
        if staged_names != set(paths):
            extra = sorted(staged_names - set(paths))
            missing = sorted(set(paths) - staged_names)
            raise KbError(
                f"{who}: staged set differs from the {name} set (extra: {extra}; "
                f"missing: {missing}); nothing committed"
            )
        staged_changes = [
            publish.Change(
                change.status,
                git_paths.to_content_path(change.path, prefix),
                None
                if change.old_path is None
                else git_paths.to_content_path(change.old_path, prefix),
            )
            for change in publish.parse_name_status(
                _git_output(
                    root,
                    "diff",
                    "--cached",
                    "--name-status",
                    "-M",
                    "-z",
                    "--no-ext-diff",
                    message="cannot read the staged set",
                    who=who,
                )
            )
        ]
        message = render(staged_changes)
        subject = message.splitlines()[0]
        _scan_message(git_directory, message, who)
        text = _write_scratch_file(git_directory, message.encode("utf-8"), who)
        expected_tree = _git_output(
            root, "write-tree", message=f"cannot snapshot the staged {name} set", who=who
        ).strip()
        commit_attempted = True
        commit_result = git.run(root, "commit", "-q", "-F", str(text), optional_locks=False)
        if commit_result.returncode != 0:
            reported = (commit_result.stderr or commit_result.stdout).rstrip("\n")
            raise KbError(f"{who}: commit failed: {reported}")
        return head_commit(root, who)
    except BaseException as error:
        if commit_attempted:
            inspection = commit.inspect(
                lambda: commit.prove_tree(
                    root,
                    commit.identify(
                        root,
                        previous_head,
                        subject,
                        allow_unborn=False,
                        optional_locks=False,
                        commit_name=f"this {name} commit",
                        head_fallback="cannot inspect HEAD",
                    ),
                    expected_tree,
                )
            )
            if inspection.outcome == "committed":
                if reported is not None:
                    assert inspection.head is not None
                    sys.stderr.write(f"{who}: warning: {commit.committed_with_error(reported)}\n")
                    return inspection.head
                raise
            if inspection.outcome == "unknown":
                message = commit.uncertain_message(
                    who, _listing(paths), f"{name} files and index", inspection.detail
                )
                raise KbError(message) from error
        try:
            unstage_error = commit.unstage(root, paths, method="reset", optional_locks=False)
        except BaseException as rollback_error:
            detail = str(rollback_error) or "cleanup was interrupted"
            raise KbError(f"{unstage_failed}: {detail}; original failure: {error}") from (
                rollback_error
            )
        if unstage_error is not None:
            raise KbError(
                f"{unstage_failed}: {unstage_error}; original failure: {error}"
            ) from error
        if rewrite is not None and rewritten:
            try:
                _undo_rewrite(root, git_directory, rewrite)
            except (OSError, KbError) as undo_error:
                raise KbError(
                    f"{who}: cannot restore the {name} files: {undo_error}; "
                    f"original failure: {error}"
                ) from error
        raise
    finally:
        if text is not None:
            text.unlink(missing_ok=True)


def _undo_rewrite(root: Path, git_directory: Path, rewrite: Rewrite) -> None:
    """Put the original content back, unless another writer changed the file since."""
    target = root / rewrite.path
    content = target.read_bytes()
    if content == rewrite.replacement:
        _replace_manifest_bytes(git_directory, target, rewrite.original)
    elif content != rewrite.original:
        sys.stderr.write(
            f"curate: warning: {rewrite.path} changed while this command ran; left as it is\n"
        )


def _stage(root: Path, git_directory: Path, paths: Sequence[str], name: str, who: str) -> None:
    """Stage exactly these paths. A deleted path must still be in the index."""
    pathspec = _write_scratch_file(git_directory, _nul_terminated(paths), who)
    try:
        staged = git.run(
            root,
            "--literal-pathspecs",
            "add",
            "--all",
            f"--pathspec-from-file={pathspec}",
            "--pathspec-file-nul",
            optional_locks=False,
        )
    finally:
        pathspec.unlink(missing_ok=True)
    if staged.returncode != 0:
        detail = staged.stderr.rstrip("\n")
        raise KbError(f"{who}: cannot stage the {name} set: {detail}")


def _scan_message(git_directory: Path, message: str, who: str) -> None:
    """Scan the rendered commit message. Reasons were scanned on entry, so a match is internal."""
    found = secrets.findings(scratch.shared_directory(git_directory, who), message)
    if found:
        kinds = ", ".join(sorted({kind for kind, _ in found}))
        raise KbError(f"{who}: the commit message matched a secret check ({kinds}); internal error")


def _git_output(root: Path, *words: str, message: str, who: str = "curate") -> str:
    result = git.run(root, *words, optional_locks=False)
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"{who}: {message}" + (f": {detail}" if detail else ""))
    return result.stdout


def _listing(paths: Sequence[str]) -> str:
    shown = ", ".join(sorted(paths)[:MAX_REPORT_ITEMS])
    omitted = len(paths) - MAX_REPORT_ITEMS
    return f"{shown}, and {omitted} more" if omitted > 0 else shown


def _nul_terminated(paths: Sequence[str]) -> bytes:
    return "".join(f"{path}\0" for path in paths).encode("utf-8")


def scan_completion_text(
    git_directory: Path, destination_words: Sequence[str], reason: str | None, who: str = "curate"
) -> None:
    """Scan supplied locators and reasons before diagnostics or state writes."""
    entries = [(f"destination {index}", word) for index, word in enumerate(destination_words, 1)]
    if reason is not None:
        entries.append(("--reason", reason))
    if not entries:
        return
    scan_directory = scratch.shared_directory(git_directory, who)
    for label, value in entries:
        findings = secrets.findings(scan_directory, value)
        if findings:
            detectors = ", ".join(sorted({detector for detector, _line in findings}))
            raise KbError(f"{who}: possible secret in {label}: {detectors}")


def _replace_manifest_bytes(git_directory: Path, target: Path, content: bytes) -> None:
    """Atomically replace one existing manifest from the common Git scratch directory."""
    temporary = _write_scratch_file(git_directory, content)
    try:
        if target.is_symlink() or not target.is_file():
            raise KbError(f"curate: batch manifest is missing or unsafe: {target.name}")
        temporary.chmod(stat.S_IMODE(target.stat().st_mode))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _write_scratch_file(git_directory: Path, content: bytes, who: str = "curate") -> Path:
    """Write and fsync temporary bytes under the common Git scratch directory."""
    directory = scratch.shared_directory(git_directory, who)
    return scratch.create_file(directory, f"{who}-", ".tmp", content, flush=True)


def require_clean_tree(root: Path, allowed: Collection[str] = (), who: str = "curate") -> None:
    """Refuse selection when the index or worktree contains non-lock changes."""
    result = git.run_bytes(
        root, "status", "--porcelain=v1", "-z", "--untracked-files=all", optional_locks=False
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise KbError(f"{who}: cannot inspect Git status" + (f": {detail}" if detail else ""))
    prefix = git_paths.repository_prefix(root, who)
    dirty = [
        git_paths.to_content_path(path, prefix)
        for entry in git_status.parse_porcelain(os.fsdecode(result.stdout), command=who)
        for path in (entry.path, entry.old_path)
        if path is not None
    ]
    dirty = [path for path in dirty if path not in allowed]
    if dirty:
        listing = ", ".join(sorted(set(dirty)))
        raise KbError(f"{who}: content repository has uncommitted changes: {listing}")


def has_open_batch(root: Path, who: str = "curate") -> str | None:
    """Return the run ID of an untracked or added batch manifest, if any."""
    status = git.run_bytes(
        root,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--no-renames",
        "--",
        BATCHES,
        optional_locks=False,
    )
    if status.returncode != 0:
        detail = status.stderr.decode("utf-8", errors="replace").strip()
        raise KbError(f"{who}: cannot inspect batch manifests" + (f": {detail}" if detail else ""))
    prefix = git_paths.repository_prefix(root, who)
    for entry in git_status.parse_porcelain(os.fsdecode(status.stdout), command=who):
        if entry.code != "??" and not entry.code.startswith("A"):
            continue
        path = Path(git_paths.to_content_path(entry.path, prefix))
        if path.parent.as_posix() != BATCHES or path.suffix != ".json":
            continue
        try:
            curation.validate_run_id(path.stem)
        except curation.StateError:
            continue
        return path.stem
    return None
