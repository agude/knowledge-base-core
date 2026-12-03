"""Replay the commits explicitly selected for a rewritten curation branch."""

import hashlib
import json
import shlex
import subprocess
from collections.abc import Sequence
from pathlib import Path

from kb import curation_refs, git, scratch
from kb.curate_conflicts import git_output, is_ancestor
from kb.errors import KbError


def outgoing(root: Path, tip: str) -> tuple[str, ...]:
    """List all outgoing commits with parents before children."""
    return tuple(
        git_output(
            root,
            "rev-list",
            "--reverse",
            "--topo-order",
            f"{tip}..HEAD",
            message="cannot inspect publication history",
        ).splitlines()
    )


def describe(root: Path, commits: Sequence[str], *, recovery: bool = False) -> list[str]:
    """Show the commit, author date and subject used in the curator's review."""
    if not commits:
        return []
    result = git.run(
        root,
        "log",
        "--no-walk=unsorted",
        "--no-show-signature",
        "--stdin",
        "-z",
        "--format=%h %aI %s",
        input_text="\n".join((*commits, "")),
        optional_locks=False,
    )
    if result.returncode != 0:
        raise KbError(f"curate: cannot list commits for review: {result.stderr.strip()}")
    lines = result.stdout.removesuffix("\0").split("\0")
    if recovery:
        return [
            f"  {line}\n    Recover with: git cherry-pick "
            f"{'-m 1 ' if len(_parents(root, commit)) > 1 else ''}{commit}"
            for line, commit in zip(lines, commits, strict=True)
        ]
    return [f"  {line}" for line in lines]


def resolve_keeps(root: Path, keeps: Sequence[str]) -> dict[str, str]:
    """Resolve each command-line commit, including abbreviated IDs."""
    commits: dict[str, str] = {}
    for keep in keeps:
        resolved = git.run(
            root,
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{keep}^{{commit}}",
            optional_locks=False,
        )
        if resolved.returncode != 0:
            raise KbError(f"curate: --keep commit is unavailable: {keep}")
        commits[keep] = resolved.stdout.strip()
    return commits


def replay(
    root: Path,
    git_directory: Path,
    run_id: str,
    tip: str,
    keeps: dict[str, str],
    batches: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Write the exact todo list and leave a normal rebase on conflict."""
    commits = outgoing(root, tip)
    keep_ids = set(keeps.values())
    ordered_keeps = tuple(commit for commit in commits if commit in keep_ids)
    batch_commits = set(batches.values())
    dropped = tuple(commit for commit in commits if commit not in keep_ids | batch_commits)
    lines = describe(root, dropped, recovery=True)
    old_tip = git_output(root, "rev-parse", "HEAD", message="cannot read HEAD").strip()
    print(f"Previous tip: {old_tip}")
    if lines:
        print("Dropped by this replay:")
        print("\n".join(lines))

    # The final todo command runs after a successful --continue as well.
    marker = curation_refs.refname(run_id, "replayed")
    picks = [*_pick_commits(root, ordered_keeps), *dict.fromkeys(batches.values())]
    todo = "".join(f"pick {commit}\n" for commit in picks)
    todo += f"exec git update-ref {marker} HEAD\n"
    directory = scratch.shared_directory(git_directory, "curate")
    path = scratch.create_file(directory, "rebase-", ".todo", todo.encode("utf-8"))
    try:
        curation_refs.delete(root, run_id, ("replayed",))
        plan = _plan(tip, tuple(keeps), tuple(batches))
        curation_refs.write_data(root, run_id, "pending", f"{len(keep_ids)}\n{plan}")
        git_output(
            root,
            "update-ref",
            "--create-reflog",
            "-m",
            "kb curate: before reviewed replay",
            "HEAD",
            old_tip,
            old_tip,
            message="cannot retain the previous tip in the reflog",
        )
        editor = f'copy_todo () {{ cat {shlex.quote(path.as_posix())} > "$1"; }}; copy_todo'
        return git.run(
            root,
            "-c",
            "rebase.autoStash=false",
            "rebase",
            "--interactive",
            "--no-fork-point",
            "--no-rebase-merges",
            "--no-update-refs",
            "--reapply-cherry-picks",
            "--empty=keep",
            "--onto",
            tip,
            tip,
            env={"GIT_SEQUENCE_EDITOR": editor},
        )
    finally:
        path.unlink(missing_ok=True)


def replayed_keep_tip(
    root: Path, run_id: str, tip: str, keep_words: Sequence[str], batches: dict[str, str]
) -> str | None:
    """Return the last replayed keep, or the reviewed SHA for a replay with no keeps."""
    replayed = curation_refs.read(root, run_id, "replayed")
    if (
        replayed is None
        or replayed != git_output(root, "rev-parse", "HEAD", message="cannot read HEAD").strip()
    ):
        return None
    pending = curation_refs.read_data(root, run_id, "pending")
    count, _, plan = (pending or "").partition("\n")
    if plan != _plan(tip, keep_words, tuple(batches)):
        return None
    keep_count = int(count)
    commits = outgoing(root, tip)
    batch_commits = tuple(dict.fromkeys(batches.values()))
    if len(commits) != keep_count + len(batch_commits) or commits[keep_count:] != batch_commits:
        raise KbError(
            "curate: the completed rebase does not match the selected commits; "
            "review the current branch before rerunning with its commit IDs"
        )
    return commits[keep_count - 1] if keep_count else tip


def kept(root: Path, run_id: str, tip: str) -> set[str]:
    """Read the exact commit IDs approved on an ancestor of the fetched tip."""
    keep_tip = curation_refs.read(root, run_id, "keep")
    if keep_tip is None:
        return set()
    reviewed = curation_refs.read(root, run_id, "reviewed")
    if reviewed is None or not is_ancestor(root, reviewed, tip):
        return set()
    return set(
        git_output(
            root,
            "rev-list",
            "--first-parent",
            f"{reviewed}..{keep_tip}",
            message="cannot read kept commits",
        ).splitlines()
    )


def _plan(tip: str, keep_words: Sequence[str], runs: tuple[str, ...]) -> str:
    # Match the rerun even for relative revisions, without saving user-supplied text.
    options = json.dumps(sorted(set(keep_words))).encode("utf-8")
    return json.dumps([tip, hashlib.sha256(options).hexdigest(), runs])


def _parents(root: Path, commit: str) -> list[str]:
    content = git_output(
        root,
        "rev-list",
        "--parents",
        "-n",
        "1",
        commit,
        message="cannot inspect commit parents",
    )
    return content.split()[1:]


def _pick_commits(root: Path, commits: Sequence[str]) -> list[str]:
    return [
        _first_parent_patch(root, commit) if len(_parents(root, commit)) > 1 else commit
        for commit in commits
    ]


def _first_parent_patch(root: Path, commit: str) -> str:
    # A linear replay of a kept merge applies its first-parent diff, as cherry-pick -m 1 does.
    original = git.run_bytes(root, "cat-file", "commit", commit, optional_locks=False)
    if original.returncode != 0:
        raise KbError(f"curate: cannot read kept merge {commit}")
    headers, _, message = original.stdout.partition(b"\n\n")
    lines = headers.split(b"\n")
    parent = next(line for line in lines if line.startswith(b"parent "))
    retained = [
        line
        for line in lines
        if line.startswith((b"tree ", b"author ", b"committer ", b"encoding "))
    ]
    flattened = b"\n".join([retained[0], parent, *retained[1:], b"", message])
    result = git.run_bytes(
        root, "hash-object", "-t", "commit", "-w", "--stdin", input_bytes=flattened
    )
    if result.returncode != 0:
        raise KbError(f"curate: cannot prepare kept merge {commit}")
    return result.stdout.decode("ascii").strip()
