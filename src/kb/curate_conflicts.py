"""Detect curation pages that would be rebased over another change."""

import posixpath
import shlex
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from kb import curation, curation_refs, git, git_paths, links, model, publish
from kb.errors import KbError


@dataclass(frozen=True)
class Commit:
    """A short commit identifier and its subject."""

    short_id: str
    subject: str


@dataclass
class Conflict:
    """An upstream page that conflicts with a batch page or one of its links."""

    sources: set[str] = field(default_factory=set)
    local: bool = False
    remote: bool = False
    remote_paths: set[str] = field(default_factory=set)


class OverlapError(KbError):
    """A reviewed batch page changed on another side of the batch."""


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
    creation_base: str | None = None,
) -> None:
    """Raise with changed pages and commits when a rebase would cross a batch page."""
    batch_pages = _page_paths(batch_changes)
    if not batch_pages:
        return
    if base_commit is None:
        reviewed = (
            upstream_sha
            or git_output(root, "rev-parse", "--verify", "HEAD", message="cannot read HEAD").strip()
        )
        raise OverlapError(
            f"curate: batch has no base_commit; cannot check for overlapping changes; "
            f"review the batch pages, then recover with: kb curate rebase {run_id} {reviewed}"
        )
    _require_commit(root, base_commit)
    head = git_output(root, "rev-parse", "--verify", "HEAD", message="cannot read HEAD").strip()
    if check_local and not is_ancestor(root, base_commit, head):
        raise KbError(
            f"curate: base_commit {base_commit} is not an ancestor of HEAD; "
            f"cannot check local changes; recover with: kb curate rebase {run_id} {head}"
        )

    local_ranges = (
        _ranges(root, base_commit, head, batch_commit, side="before") if check_local else []
    )
    local_changes = [change for revision in local_ranges for change in _changes(root, *revision)]
    if (
        local_changes
        and creation_base is not None
        and creation_base != base_commit
        and git.commit_exists(root, creation_base)
    ):
        # Rebasing also replays local commits that were already in the batch's starting tree.
        since_creation = _page_paths(_changes(root, creation_base, local_ranges[-1][1]))
        local_changes = [
            change for change in local_changes if _page_paths((change,)) & since_creation
        ]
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
                if merge_base.returncode != 0:
                    raise KbError(
                        f"curate: base_commit {base_commit} has no common history with "
                        f"{upstream_name or upstream_sha}; the upstream history was rewritten; "
                        f"recover with: kb curate rebase {run_id} {upstream_sha}"
                    )
                remote_base = merge_base.stdout.strip()
            remote_ranges = _ranges(root, remote_base, upstream_sha, batch_commit, side="after")
            remote_changes = [
                change for revision in remote_ranges for change in _changes(root, *revision)
            ]

    conflicts: dict[str, Conflict] = defaultdict(Conflict)
    _add_direct_conflicts(conflicts, batch_changes, local_changes, local=True)
    _add_direct_conflicts(conflicts, batch_changes, remote_changes, local=False)
    if remote_changes:
        _add_link_conflicts(
            root,
            conflicts,
            batch_changes,
            remote_changes,
            batch_revision=batch_commit,
            remote_revision=upstream_sha,
        )
    if conflicts:
        raise OverlapError(
            _format_conflicts(
                root,
                conflicts,
                base_commit,
                local_ranges,
                remote_ranges,
                run_id,
                head,
                batch_commit,
                upstream_sha if remote_changes else None,
                upstream_name,
            )
        )


def page_changes(root: Path, base: str, head: str) -> tuple[publish.Change, ...]:
    """Return changed knowledge pages between two commits, with rename paths retained."""
    return tuple(_changes(root, base, head))


def unpublished_batch(
    root: Path,
    branch: str,
    *,
    who: str,
    exclude: str | None = None,
) -> str | None:
    """Return one unpublished batch ID for commands that must hold publication."""
    batches = unpublished_batches(root, branch, who=who)
    return next((run_id for run_id in batches if run_id != exclude), None)


def unpublished_batches(
    root: Path, branch: str, *, who: str, upstream_sha: str | None = None
) -> dict[str, str]:
    """Return unpublished batch IDs and commits in history order."""
    if git.run(root, "remote", "get-url", "origin", optional_locks=False).returncode != 0:
        return {}
    tracking_ref = f"refs/remotes/origin/{branch}"
    if upstream_sha is None and (
        git.run(root, "show-ref", "--verify", "--quiet", tracking_ref).returncode == 0
    ):
        upstream_sha = tracking_ref
    prefix = git_paths.repository_prefix(root, who)
    pathspec = f":(top,literal){prefix}observations/batches/"
    result = git.run(
        root,
        "log",
        "--reverse",
        "--topo-order",
        "--diff-filter=A",
        "--format=%H",
        f"{upstream_sha}..HEAD" if upstream_sha is not None else "HEAD",
        "--",
        pathspec,
        optional_locks=False,
    )
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(
            f"{who}: cannot inspect unpublished batches" + (f": {detail}" if detail else "")
        )
    batches: dict[str, str] = {}
    for commit in result.stdout.splitlines():
        added = git.run(
            root,
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "--diff-filter=A",
            "-r",
            commit,
            "--",
            pathspec,
            optional_locks=False,
        )
        if added.returncode != 0:
            detail = added.stderr.rstrip("\n")
            raise KbError(
                f"{who}: cannot inspect unpublished batches" + (f": {detail}" if detail else "")
            )
        for repository_path in added.stdout.splitlines():
            content_path = git_paths.to_content_path(repository_path, prefix)
            manifest = Path(content_path)
            if manifest.suffix != ".json" or manifest.parent.as_posix() != "observations/batches":
                continue
            try:
                curation.validate_run_id(manifest.stem)
            except curation.StateError:
                continue
            if (
                upstream_sha is not None
                or curation_refs.read(root, manifest.stem, "base") is not None
            ):
                batches[manifest.stem] = commit
    return batches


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
        if not is_ancestor(root, base, parent):
            raise KbError(
                f"curate: base_commit {base} is not an ancestor of the batch commit parent; "
                "cannot check local changes"
            )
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


def _add_link_conflicts(
    root: Path,
    conflicts: dict[str, Conflict],
    batch_changes: Sequence[publish.Change],
    upstream_changes: Sequence[publish.Change],
    *,
    batch_revision: str | None,
    remote_revision: str | None,
) -> None:
    remote_removed = _removed_pages(upstream_changes)
    if remote_removed:
        for change in batch_changes:
            if change.status == "D" or not publish.is_article(change.path):
                continue
            text = _article_text(root, change.path, batch_revision)
            document = model.parse(change.path, text)
            for target_path in linked_targets(document) & remote_removed:
                conflict = conflicts[target_path]
                conflict.remote = True
                conflict.sources.add(change.path)

    batch_removed = _removed_pages(batch_changes)
    if batch_removed:
        for change in upstream_changes:
            if change.status == "D" or not publish.is_article(change.path):
                continue
            text = _article_text(root, change.path, remote_revision)
            document = model.parse(change.path, text)
            for target_path in linked_targets(document) & batch_removed:
                conflict = conflicts[target_path]
                conflict.remote = True
                conflict.sources.add(change.path)
                conflict.remote_paths.add(change.path)


def _removed_pages(changes: Sequence[publish.Change]) -> set[str]:
    return {
        path
        for change in changes
        if change.status in {"D", "R"}
        for path in (change.path, change.old_path if change.status == "R" else None)
        if path is not None and publish.is_article(path)
    }


def linked_targets(document: model.Document) -> set[str]:
    """Return normalized local Markdown link paths from one changed article."""
    found: set[str] = set()
    for reference in links.references(document):
        target = reference.local_target(decode_percent_escapes=True)
        if target is not None:
            found.add(posixpath.normpath(target.path))
    return found


def _article_text(root: Path, path: str, revision: str | None) -> str:
    if revision is None:
        try:
            return (root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise KbError(f"curate: cannot read changed page {path}: {error}") from error
    prefix = git_paths.repository_prefix(root, "curate")
    repository_path = git_paths.to_repository_path(path, prefix)
    result = git.run(root, "show", f"{revision}:{repository_path}", optional_locks=False)
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"curate: cannot read changed page {path} from {revision}: {detail}")
    return result.stdout


def _format_conflicts(
    root: Path,
    conflicts: dict[str, Conflict],
    base: str,
    local_ranges: Sequence[tuple[str, str]],
    remote_ranges: Sequence[tuple[str, str]],
    run_id: str,
    head_sha: str,
    batch_commit: str | None,
    upstream_sha: str | None,
    upstream_name: str | None,
) -> str:
    lines = [f"curate: batch pages overlap changes since {base}; re-read and reconcile them:"]
    if upstream_sha is not None:
        label = upstream_name or "upstream"
        lines.append(f"  checked {label}: {upstream_sha}")
    if any(conflict.remote for conflict in conflicts.values()):
        review_sha = upstream_sha or head_sha
    elif batch_commit is not None:
        review_sha = commit_parent(root, batch_commit)
    else:
        review_sha = head_sha
    for path, conflict in sorted(conflicts.items()):
        sources = (
            f" (linked from {', '.join(sorted(conflict.sources))})" if conflict.sources else ""
        )
        lines.append(f"  {path}{sources}")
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
            changed_paths = sorted(conflict.remote_paths or {path})
            for changed_path in changed_paths:
                commits = _commits_for_path(root, remote_ranges, changed_path)
                lines.extend(
                    f"    {upstream_name or 'upstream'} @ {upstream_sha}: "
                    f"{commit.short_id} {commit.subject}"
                    for commit in commits
                )
                remote_base = remote_ranges[0][0] if remote_ranges else base
                changed_argument = shlex.quote(changed_path)
                lines.append(
                    f"    see: git diff {remote_base}..{upstream_sha} -- {changed_argument}"
                )
    lines.append(
        "Review these upstream edits, reconcile the batch pages, then run: "
        f"kb curate rebase {run_id} {review_sha}"
    )
    return "\n".join(lines)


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
