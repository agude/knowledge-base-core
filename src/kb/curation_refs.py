"""Per-clone Git refs for curation review state."""

from collections.abc import Sequence
from pathlib import Path

from kb import curation, git
from kb.errors import KbError

PREFIX = "refs/kb/curate"
KINDS = frozenset(
    {"base", "upstream", "tracking", "rewrite", "reviewed", "keep", "pending", "replayed"}
)


def refname(run_id: str, kind: str) -> str:
    """Return a validated ref for one batch's review state."""
    curation.validate_run_id(run_id)
    if kind not in KINDS:
        raise ValueError(f"unknown curation ref kind: {kind}")
    return f"{PREFIX}/{run_id}/{kind}"


def read(root: Path, run_id: str, kind: str) -> str | None:
    """Read a batch ref, or return None when it has not been set."""
    name = refname(run_id, kind)
    return _read_name(root, name)


def write(
    root: Path,
    run_id: str,
    *,
    base: str | None = None,
    upstream: str | None = None,
    rewrite: str | None = None,
    reviewed: str | None = None,
    keep: str | None = None,
) -> None:
    """Record the available review commits together in one Git ref transaction."""
    commands = []
    for kind, commit in (
        ("base", base),
        ("upstream", upstream),
        ("rewrite", rewrite),
        ("reviewed", reviewed),
        ("keep", keep),
    ):
        if commit is None:
            continue
        name = refname(run_id, kind)
        if not curation.is_commit_id(commit):
            raise KbError(f"curate: invalid commit for {name}: {commit}")
        if not git.commit_exists(root, commit):
            raise KbError(f"curate: commit is unavailable for {name}: {commit}")
        commands.append(f"update {name} {commit}")
    if commands:
        _transaction(root, run_id, commands, action="update", log=rewrite is not None)


def read_data(root: Path, run_id: str, kind: str) -> str | None:
    """Read the contents of a local state blob."""
    object_id = read(root, run_id, kind)
    if object_id is None:
        return None
    result = git.run(root, "cat-file", "blob", object_id, optional_locks=False)
    if result.returncode != 0:
        raise KbError(f"curate: cannot read {kind} for batch {run_id}: {result.stderr.strip()}")
    return result.stdout


def write_data(root: Path, run_id: str, kind: str, data: str) -> None:
    """Store clone-local state outside the batch manifest."""
    result = git.run(root, "hash-object", "-w", "--stdin", input_text=data)
    if result.returncode != 0:
        raise KbError(f"curate: cannot save {kind} for batch {run_id}: {result.stderr.strip()}")
    _transaction(
        root, run_id, [f"update {refname(run_id, kind)} {result.stdout.strip()}"], action="update"
    )


def delete(root: Path, run_id: str, kinds: Sequence[str] = tuple(sorted(KINDS))) -> None:
    """Delete the batch's review refs in one Git ref transaction."""
    names = [refname(run_id, kind) for kind in kinds]
    current = {name: _read_name(root, name) for name in names}
    commands = [f"delete {name} {commit}" for name, commit in current.items() if commit is not None]
    if commands:
        _transaction(root, run_id, commands, action="remove")


def _transaction(
    root: Path, run_id: str, commands: list[str], *, action: str, log: bool = False
) -> None:
    result = git.run(
        root,
        "update-ref",
        *(("--create-reflog",) if log else ()),
        "--stdin",
        optional_locks=False,
        input_text="\n".join(("start", *commands, "prepare", "commit", "")),
    )
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(
            f"curate: cannot {action} refs for batch {run_id}" + (f": {detail}" if detail else "")
        )


def refs(root: Path) -> tuple[str, ...]:
    """List all refs under the curation namespace for doctor checks."""
    result = git.run(root, "for-each-ref", "--format=%(refname)", PREFIX, optional_locks=False)
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError("curate: cannot list curation refs" + (f": {detail}" if detail else ""))
    return tuple(line for line in result.stdout.splitlines() if line)


def _read_name(root: Path, name: str) -> str | None:
    object_type = "blob" if name.rsplit("/", 1)[1] in {"tracking", "pending"} else "commit"
    result = git.run(
        root, "rev-parse", "--verify", "--quiet", f"{name}^{{{object_type}}}", optional_locks=False
    )
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"curate: cannot read {name}" + (f": {detail}" if detail else ""))
    return result.stdout.strip()
