"""Detect curation pages that would be rebased over another change."""

import posixpath
import shlex
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from kb import git, git_paths, links, model, publish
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


def refuse_overlaps(
    root: Path,
    base_commit: str | None,
    batch_changes: Sequence[publish.Change],
    *,
    run_id: str,
    batch_commit: str | None = None,
    upstream_ref: str | None = None,
) -> None:
    """Raise with changed pages and commits when a rebase would cross a batch page."""
    if base_commit is None:
        raise KbError("curate: batch has no base_commit; cannot check for overlapping changes")
    _require_commit(root, base_commit)
    head = _git_output(root, "rev-parse", "--verify", "HEAD", message="cannot read HEAD").strip()
    if not _is_ancestor(root, base_commit, head):
        raise KbError(
            f"curate: base_commit {base_commit} is not an ancestor of HEAD; "
            "cannot check local changes"
        )

    local_ranges = _local_ranges(root, base_commit, head, batch_commit)
    local_changes = [change for revision in local_ranges for change in _changes(root, *revision)]
    remote_changes: list[publish.Change] = []
    remote_ranges: list[tuple[str, str]] = []
    if upstream_ref is not None:
        if _is_ancestor(root, base_commit, upstream_ref):
            remote_ranges = _remote_ranges(root, base_commit, upstream_ref, batch_commit)
            remote_changes = [
                change for revision in remote_ranges for change in _changes(root, *revision)
            ]
        elif _is_ancestor(root, upstream_ref, base_commit):
            # The fetched branch is behind a local base, so it has no newer upstream changes.
            remote_changes = []
        else:
            merge_base = git.run(
                root, "merge-base", base_commit, upstream_ref, optional_locks=False
            )
            if merge_base.returncode != 0:
                raise KbError(
                    f"curate: base_commit {base_commit} has no common history with {upstream_ref}; "
                    "the upstream history was rewritten, so finish cannot check it"
                )
            common_ancestor = merge_base.stdout.strip()
            if batch_commit is not None and _is_ancestor(root, batch_commit, upstream_ref):
                remote_ranges = _remote_ranges(root, base_commit, upstream_ref, batch_commit)
            else:
                remote_ranges = [(common_ancestor, upstream_ref)]
            remote_changes = [
                change for revision in remote_ranges for change in _changes(root, *revision)
            ]

    batch_pages = _page_paths(batch_changes)
    if not batch_pages:
        return
    conflicts: dict[str, Conflict] = defaultdict(Conflict)
    _add_direct_conflicts(conflicts, batch_pages, local_changes, local=True)
    _add_direct_conflicts(conflicts, batch_pages, remote_changes, local=False)
    if remote_changes:
        _add_removed_link_conflicts(root, conflicts, batch_changes, remote_changes, batch_commit)
    if conflicts:
        raise KbError(
            _format_conflicts(
                root,
                conflicts,
                base_commit,
                local_ranges,
                remote_ranges,
                run_id,
                upstream_ref if remote_changes else None,
            )
        )


def page_changes(root: Path, base: str, head: str) -> tuple[publish.Change, ...]:
    """Return changed knowledge pages between two commits, with rename paths retained."""
    return tuple(_changes(root, base, head))


def _local_ranges(
    root: Path, base: str, head: str, batch_commit: str | None
) -> list[tuple[str, str]]:
    if batch_commit is None:
        return [(base, head)]
    parent = _git_output(
        root, "rev-parse", "--verify", f"{batch_commit}^", message="cannot read batch commit parent"
    ).strip()
    if not _is_ancestor(root, batch_commit, head):
        raise KbError(f"curate: batch commit {batch_commit} is not an ancestor of HEAD")
    ranges: list[tuple[str, str]] = []
    if base != parent:
        if not _is_ancestor(root, base, parent):
            raise KbError(
                f"curate: base_commit {base} is not an ancestor of the batch commit parent; "
                "cannot check local changes"
            )
        ranges.append((base, parent))
    if batch_commit != head:
        ranges.append((batch_commit, head))
    return ranges


def _remote_ranges(
    root: Path, base: str, upstream: str, batch_commit: str | None
) -> list[tuple[str, str]]:
    """Exclude the batch's own commit after it has already reached the upstream branch."""
    if batch_commit is None or not _is_ancestor(root, batch_commit, upstream):
        return [(base, upstream)]
    parent = _git_output(
        root, "rev-parse", "--verify", f"{batch_commit}^", message="cannot read batch commit parent"
    ).strip()
    ranges: list[tuple[str, str]] = []
    if base != parent:
        if not _is_ancestor(root, base, parent):
            raise KbError(
                f"curate: base_commit {base} is not an ancestor of the batch commit parent; "
                "cannot check upstream changes"
            )
        ranges.append((base, parent))
    if batch_commit != upstream:
        ranges.append((batch_commit, upstream))
    return ranges


def _require_commit(root: Path, revision: str) -> None:
    result = git.run(root, "cat-file", "-e", f"{revision}^{{commit}}", optional_locks=False)
    if result.returncode != 0:
        raise KbError(f"curate: base_commit {revision} is unavailable; cannot check changes")


def _git_output(root: Path, *words: str, message: str) -> str:
    result = git.run(root, *words, optional_locks=False)
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"curate: {message}" + (f": {detail}" if detail else ""))
    return result.stdout


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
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


def _add_direct_conflicts(
    conflicts: dict[str, Conflict],
    batch_pages: set[str],
    other_changes: Sequence[publish.Change],
    *,
    local: bool,
) -> None:
    for path in batch_pages & _page_paths(other_changes):
        conflict = conflicts[path]
        if local:
            conflict.local = True
        else:
            conflict.remote = True


def _add_removed_link_conflicts(
    root: Path,
    conflicts: dict[str, Conflict],
    batch_changes: Sequence[publish.Change],
    upstream_changes: Sequence[publish.Change],
    batch_commit: str | None,
) -> None:
    removed = {
        change.old_path if change.status == "R" else change.path
        for change in upstream_changes
        if change.status == "D" or change.status == "R"
    }
    removed.discard(None)
    if not removed:
        return
    for change in batch_changes:
        if change.status == "D" or not publish.is_article(change.path):
            continue
        text = _article_text(root, change.path, batch_commit)
        document = model.parse(change.path, text)
        for target_path in linked_targets(document) & removed:
            conflicts[target_path].remote = True
            conflicts[target_path].sources.add(change.path)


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
    try:
        return result.stdout
    except UnicodeError as error:
        raise KbError(f"curate: changed page {path} is not UTF-8") from error


def _format_conflicts(
    root: Path,
    conflicts: dict[str, Conflict],
    base: str,
    local_ranges: Sequence[tuple[str, str]],
    remote_ranges: Sequence[tuple[str, str]],
    run_id: str,
    upstream_ref: str | None,
) -> str:
    lines = [f"curate: batch pages overlap changes since {base}; re-read and reconcile them:"]
    for path, conflict in sorted(conflicts.items()):
        sources = (
            f" (linked from {', '.join(sorted(conflict.sources))})" if conflict.sources else ""
        )
        lines.append(f"  {path}{sources}")
        path_argument = shlex.quote(path)
        if conflict.local:
            commits = _commits_for_path(root, local_ranges, path)
            lines.extend(
                f"    local commit: {commit.short_id} {commit.subject}" for commit in commits
            )
            lines.append(f"    see: git diff {base}..HEAD -- {path_argument}")
        if conflict.remote and upstream_ref is not None:
            commits = _commits_for_path(root, remote_ranges, path)
            lines.extend(
                f"    {upstream_ref}: {commit.short_id} {commit.subject}" for commit in commits
            )
            remote_base = remote_ranges[0][0] if remote_ranges else base
            lines.append(f"    see: git diff {remote_base}..{upstream_ref} -- {path_argument}")
    lines.append(
        "Review these upstream edits, reconcile the batch pages, then run: "
        f"kb curate rebase {run_id}"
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
