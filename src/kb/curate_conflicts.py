"""Detect curation pages that would be rebased over another change."""

import shlex
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from kb import git, git_paths, publish
from kb.errors import KbError


@dataclass(frozen=True)
class Commit:
    """A short commit identifier and its subject."""

    short_id: str
    subject: str


@dataclass
class Conflict:
    """A batch page changed by a local or upstream commit."""

    local: bool = False
    remote: bool = False


def refuse_overlaps(
    root: Path,
    base_commit: str | None,
    batch_changes: Sequence[publish.Change],
    *,
    run_id: str,
    batch_commit: str | None = None,
    upstream_sha: str | None = None,
    upstream_name: str | None = None,
    check_local: bool = True,
) -> None:
    """Raise with changed pages and commits when a rebase would cross a batch page."""
    batch_pages = _page_paths(batch_changes)
    if not batch_pages:
        return
    if base_commit is None:
        raise KbError(
            "curate: batch has no base_commit; cannot check for overlapping changes. "
            + _review_hint(run_id, upstream_sha)
        )
    _require_commit(root, base_commit)
    head = git_output(root, "rev-parse", "--verify", "HEAD", message="cannot read HEAD").strip()

    # Compare trees even if a prior rebase replayed the commit that started the batch.
    local_ranges = (
        _ranges(root, base_commit, head, batch_commit, side="before") if check_local else []
    )
    local_changes = [change for revision in local_ranges for change in _changes(root, *revision)]
    remote_changes: list[publish.Change] = []
    remote_ranges: list[tuple[str, str]] = []
    if upstream_sha is not None:
        if is_ancestor(root, upstream_sha, base_commit):
            # The fetched branch is behind a local base, so it has no newer upstream changes.
            pass
        else:
            remote_base = base_commit
            if not is_ancestor(root, base_commit, upstream_sha):
                merge_base = git.run(
                    root, "merge-base", base_commit, upstream_sha, optional_locks=False
                )
                if merge_base.returncode == 0:
                    remote_base = merge_base.stdout.strip()
                elif merge_base.returncode != 1:
                    raise KbError(f"curate: cannot find merge base: {merge_base.stderr.strip()}")
            remote_ranges = _ranges(root, remote_base, upstream_sha, batch_commit, side="after")
            remote_changes = [
                change for revision in remote_ranges for change in _changes(root, *revision)
            ]

    conflicts: dict[str, Conflict] = defaultdict(Conflict)
    _add_direct_conflicts(conflicts, batch_changes, local_changes, local=True)
    _add_direct_conflicts(conflicts, batch_changes, remote_changes, local=False)
    if conflicts:
        raise KbError(
            _format_conflicts(
                root,
                conflicts,
                base_commit,
                local_ranges,
                remote_ranges,
                run_id,
                head,
                upstream_sha,
                upstream_name,
            )
        )


def page_changes(root: Path, base: str, head: str) -> tuple[publish.Change, ...]:
    """Return changed knowledge pages between two commits, with rename paths retained."""
    return tuple(_changes(root, base, head))


def _ranges(
    root: Path,
    base: str,
    endpoint: str,
    batch_commit: str | None,
    *,
    side: str,
) -> list[tuple[str, str]]:
    """Find changes before or after a batch commit without including the batch itself."""
    if batch_commit is None:
        if is_ancestor(root, endpoint, base):
            return []
        return [(base, endpoint)]

    parent = commit_parent(root, batch_commit)
    if side == "before":
        if not is_ancestor(root, batch_commit, endpoint):
            raise KbError(f"curate: batch commit {batch_commit} is not an ancestor of HEAD")
        if is_ancestor(root, parent, base):
            return []
        return [(base, parent)]

    if is_ancestor(root, batch_commit, endpoint):
        return [] if batch_commit == endpoint else [(batch_commit, endpoint)]
    if is_ancestor(root, parent, endpoint):
        return [] if parent == endpoint else [(parent, endpoint)]
    if is_ancestor(root, endpoint, base):
        return []
    return [(base, endpoint)]


def _require_commit(root: Path, revision: str) -> None:
    if not git.commit_exists(root, revision):
        raise KbError(f"curate: base_commit {revision} is unavailable; cannot check changes")


def commit_parent(root: Path, commit: str) -> str:
    """The parent commit of a curation commit."""
    return git_output(
        root,
        "rev-parse",
        "--verify",
        f"{commit}^",
        message="cannot read batch commit parent",
    ).strip()


def git_output(root: Path, *words: str, message: str) -> str:
    result = git.run(root, *words, optional_locks=False)
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"curate: {message}" + (f": {detail}" if detail else ""))
    return result.stdout


def is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    result = git.run(
        root, "merge-base", "--is-ancestor", ancestor, descendant, optional_locks=False
    )
    if result.returncode in {0, 1}:
        return result.returncode == 0
    detail = result.stderr.rstrip("\n")
    raise KbError(
        f"curate: cannot compare {ancestor} with {descendant}" + (f": {detail}" if detail else "")
    )


def _changes(root: Path, left: str, right: str) -> list[publish.Change]:
    prefix = git_paths.repository_prefix(root, "curate")
    result = git.run(
        root,
        "diff",
        "--name-status",
        "-M",
        "-z",
        "--no-ext-diff",
        f"{left}..{right}",
        "--",
        f":(top,literal){prefix}knowledge/",
        optional_locks=False,
    )
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"curate: cannot compare page changes: {detail}")
    return [
        publish.Change(
            change.status,
            git_paths.to_content_path(change.path, prefix),
            None if change.old_path is None else git_paths.to_content_path(change.old_path, prefix),
        )
        for change in publish.parse_name_status(result.stdout)
    ]


def _page_paths(changes: Sequence[publish.Change]) -> set[str]:
    return {
        path
        for change in changes
        for path in (change.path, change.old_path)
        if path is not None and publish.is_article(path)
    }


def direct_overlaps(
    batch_changes: Sequence[publish.Change], other_changes: Sequence[publish.Change]
) -> set[str]:
    """Return overlapping paths, retaining both names when either side renamed a page."""
    batch_pages = _page_paths(batch_changes)
    other_pages = _page_paths(other_changes)
    overlaps = batch_pages & other_pages
    if not overlaps:
        return overlaps
    for change in (*batch_changes, *other_changes):
        if change.status != "R" or change.old_path is None:
            continue
        renamed_pages = _page_paths((change,))
        if overlaps & renamed_pages:
            overlaps.update(renamed_pages)
    # A worktree move can arrive as separate add/delete changes when Git cannot infer a rename.
    for changes in (batch_changes, other_changes):
        deleted = {change.path for change in changes if change.status == "D"}
        added = {change.path for change in changes if change.status == "A"}
        if overlaps & deleted:
            overlaps.update(added)
    return overlaps


def _add_direct_conflicts(
    conflicts: dict[str, Conflict],
    batch_changes: Sequence[publish.Change],
    other_changes: Sequence[publish.Change],
    *,
    local: bool,
) -> None:
    for path in direct_overlaps(batch_changes, other_changes):
        conflict = conflicts[path]
        if local:
            conflict.local = True
        else:
            conflict.remote = True


def _format_conflicts(
    root: Path,
    conflicts: dict[str, Conflict],
    base: str,
    local_ranges: Sequence[tuple[str, str]],
    remote_ranges: Sequence[tuple[str, str]],
    run_id: str,
    head_sha: str,
    upstream_sha: str | None,
    upstream_name: str | None,
) -> str:
    lines = [f"curate: batch pages overlap changes since {base}; re-read and reconcile them:"]
    if upstream_sha is not None:
        label = upstream_name or "upstream"
        lines.append(f"  checked {label}: {upstream_sha}")
    for path, conflict in sorted(conflicts.items()):
        lines.append(f"  {path}")
        path_argument = shlex.quote(path)
        if conflict.local:
            lines.append(f"    local HEAD: {head_sha}")
            commits = _commits_for_path(root, local_ranges, path)
            lines.extend(
                f"    local commit: {commit.short_id} {commit.subject}" for commit in commits
            )
            local_end = local_ranges[-1][1] if local_ranges else head_sha
            lines.append(f"    see: git diff {base}..{local_end} -- {path_argument}")
        if conflict.remote and upstream_sha is not None:
            commits = _commits_for_path(root, remote_ranges, path)
            lines.extend(
                f"    {upstream_name or 'upstream'} @ {upstream_sha}: "
                f"{commit.short_id} {commit.subject}"
                for commit in commits
            )
            remote_base = remote_ranges[0][0] if remote_ranges else base
            lines.append(f"    see: git diff {remote_base}..{upstream_sha} -- {path_argument}")
    lines.append(_review_hint(run_id, upstream_sha))
    return "\n".join(lines)


def _review_hint(run_id: str, upstream_sha: str | None) -> str:
    if upstream_sha is None:
        return "Review the batch pages and reconcile the local edits before finishing."
    return (
        "Review the edits and reconcile the batch pages, then run: "
        f"kb curate finish {run_id} --reviewed {upstream_sha}"
    )


def _commits_for_path(root: Path, revisions: Sequence[tuple[str, str]], path: str) -> list[Commit]:
    prefix = git_paths.repository_prefix(root, "curate")
    repository_path = git_paths.to_repository_path(path, prefix)
    pathspec = f":(top,literal){repository_path}"
    found: dict[str, Commit] = {}
    for left, right in revisions:
        result = git.run(
            root,
            "log",
            "--format=%h%x09%s",
            f"{left}..{right}",
            "--",
            pathspec,
            optional_locks=False,
        )
        if result.returncode != 0:
            detail = result.stderr.rstrip("\n")
            raise KbError(f"curate: cannot list commits for {path}: {detail}")
        for line in result.stdout.splitlines():
            short_id, separator, subject = line.partition("\t")
            if separator:
                found[short_id] = Commit(short_id, subject)
    return list(found.values())
