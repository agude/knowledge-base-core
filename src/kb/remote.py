"""Fetch, rebase, and push the content repository's current branch against origin.

Callers hold the writer lock. This module takes no lock and never stages or
commits. Each function reports what it did; a failure names the Git step that
stopped it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from kb import git
from kb.errors import KbError
from kb.git_paths import repository_prefix, to_content_path
from kb.git_status import parse_porcelain


@dataclass(frozen=True)
class RemoteStatus:
    """The current branch's ahead and behind counts after fetching origin."""

    branch: str
    ahead: int
    behind: int
    upstream_commit: str | None = None


@dataclass(frozen=True)
class Result:
    """What one synchronization step did.

    pulled counts commits rebased from origin, and pushed counts local commits sent
    to origin. errors holds one message per failure. A rebase conflict is aborted when
    possible; an abort failure is reported separately and stops integration.
    """

    pulled: int = 0
    pushed: int = 0
    already_in_sync: bool = False
    errors: tuple[str, ...] = ()


def dirty_paths(root: Path) -> tuple[str, ...]:
    """Paths changed in the worktree or index."""
    result = git.run(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"cannot inspect working tree: {detail}")
    prefix = repository_prefix(root, "sync")
    return tuple(to_content_path(entry.path, prefix) for entry in parse_porcelain(result.stdout))


def fetch_status(root: Path) -> tuple[RemoteStatus | None, str | None]:
    """Fetch origin's current branch and calculate ahead/behind without moving HEAD."""
    branch_result = git.run(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    if branch_result.returncode != 0:
        return None, "sync: current branch is detached"
    branch = branch_result.stdout.strip()
    remote = git.run(root, "remote", "get-url", "origin")
    if remote.returncode != 0:
        return None, "sync: no origin remote"
    fetched = git.run(root, "fetch", "--no-write-fetch-head", "origin", branch)
    if fetched.returncode != 0:
        detail = fetched.stderr.rstrip("\n")
        return None, f"sync: fetch origin/{branch} failed: {detail}"
    remote_ref = f"refs/remotes/origin/{branch}"
    exists = git.run(root, "show-ref", "--verify", "--quiet", remote_ref)
    if exists.returncode != 0:
        return None, f"sync: origin/{branch} does not exist"
    upstream = git.run(root, "rev-parse", "--verify", remote_ref)
    if upstream.returncode != 0:
        detail = upstream.stderr.rstrip("\n")
        return None, f"sync: cannot read origin/{branch}" + (f": {detail}" if detail else "")
    upstream_commit = upstream.stdout.strip()
    counts = git.run(root, "rev-list", "--left-right", "--count", f"HEAD...{upstream_commit}")
    if counts.returncode != 0:
        detail = counts.stderr.rstrip("\n")
        return None, f"sync: cannot compare with origin/{branch}: {detail}"
    values = counts.stdout.split()
    if len(values) != 2 or not all(value.isascii() and value.isdigit() for value in values):
        return None, f"sync: git returned invalid ahead/behind counts for origin/{branch}"
    return RemoteStatus(branch, int(values[0]), int(values[1]), upstream_commit), None


def integrate(
    root: Path,
    remote: RemoteStatus,
    *,
    push: bool,
    after_rebase: Callable[[str], None] | None = None,
    require_unchanged: bool = False,
    rebase_options: tuple[str, ...] = (),
) -> Result:
    """Rebase onto origin's branch when behind, then push local commits when ahead.

    The caller has checked that the worktree is clean. A rebase conflict is aborted, and
    no push follows it. The caller can record the integrated target before a push and
    require origin to still point to the checked commit.
    """
    target = remote.upstream_commit or f"origin/{remote.branch}"
    if remote.ahead == 0 and remote.behind == 0:
        return Result(already_in_sync=True)
    pulled = 0
    if remote.behind:
        rebased = git.run(root, "-c", "rebase.autoStash=false", "rebase", *rebase_options, target)
        if rebased.returncode != 0:
            aborted = git.run(root, "-c", "rebase.autoStash=false", "rebase", "--abort")
            if aborted.returncode != 0:
                detail = aborted.stderr.rstrip("\n") or "no diagnostic available"
                return Result(
                    errors=(
                        f"sync: rebase onto {target} failed",
                        f"sync: rebase --abort failed: {detail}; inspect git status and recover manually before continuing",
                    )
                )
            return Result(errors=(f"sync: rebase onto {target} failed; local commits kept",))
        pulled = remote.behind
        if after_rebase is not None:
            after_rebase(target)
    if not (remote.ahead and push):
        return Result(pulled=pulled)
    if require_unchanged:
        branch_ref = f"refs/heads/{remote.branch}"
        source = git.run(root, "rev-parse", "--verify", branch_ref)
        commit = source.stdout.strip()
        if (
            source.returncode != 0
            or git.run(root, "merge-base", "--is-ancestor", target, commit).returncode != 0
        ):
            return Result(
                pulled=pulled,
                errors=(
                    f"sync: push origin/{remote.branch} refused; local branch {remote.branch} "
                    f"no longer contains {target}",
                ),
            )
        # The ancestry check makes this a fast-forward push. The lease also rejects a rewind.
        pushed = git.run(
            root,
            "push",
            f"--force-with-lease={branch_ref}:{target}",
            "origin",
            f"{commit}:{branch_ref}",
        )
    else:
        pushed = git.run(root, "push", "origin", remote.branch)
    if pushed.returncode != 0:
        detail = pushed.stderr.rstrip("\n")
        return Result(
            pulled=pulled,
            errors=(f"sync: push origin/{remote.branch} failed: {detail}",),
        )
    return Result(pulled=pulled, pushed=remote.ahead)
