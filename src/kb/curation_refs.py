"""Per-clone Git refs for curation review state."""

from pathlib import Path

from kb import curation, git
from kb.errors import KbError

PREFIX = "refs/kb/curate"
KINDS = frozenset({"base", "upstream"})


def refname(run_id: str, kind: str) -> str:
    """Return a validated ref for one batch's review state."""
    curation.validate_run_id(run_id)
    if kind not in KINDS:
        raise ValueError(f"unknown curation ref kind: {kind}")
    return f"{PREFIX}/{run_id}/{kind}"


def read(root: Path, run_id: str, kind: str) -> str | None:
    """Read a batch ref, or return None when it has not been set."""
    name = refname(run_id, kind)
    result = git.run(
        root, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", optional_locks=False
    )
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"curate: cannot read {name}" + (f": {detail}" if detail else ""))
    return result.stdout.strip()


def write(root: Path, run_id: str, kind: str, commit: str) -> None:
    """Point a batch ref at an existing commit."""
    name = refname(run_id, kind)
    if not curation.is_commit_id(commit):
        raise KbError(f"curate: invalid commit for {name}: {commit}")
    available = git.run(root, "cat-file", "-e", f"{commit}^{{commit}}", optional_locks=False)
    if available.returncode != 0:
        raise KbError(f"curate: commit is unavailable for {name}: {commit}")
    result = git.run(root, "update-ref", name, commit, optional_locks=False)
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"curate: cannot update {name}" + (f": {detail}" if detail else ""))


def delete(root: Path, run_id: str) -> None:
    """Delete both review refs in one Git ref transaction."""
    names = [refname(run_id, kind) for kind in sorted(KINDS)]
    current = {name: _read_name(root, name) for name in names}
    commands = ["start"]
    commands.extend(
        f"delete {name} {commit}" for name, commit in current.items() if commit is not None
    )
    if len(commands) == 1:
        return
    commands.extend(("prepare", "commit"))
    result = git.run(
        root,
        "update-ref",
        "--stdin",
        optional_locks=False,
        input_text="\n".join(commands) + "\n",
    )
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(
            f"curate: cannot remove refs for batch {run_id}" + (f": {detail}" if detail else "")
        )


def refs(root: Path) -> tuple[str, ...]:
    """List all refs under the curation namespace for doctor checks."""
    result = git.run(root, "for-each-ref", "--format=%(refname)", PREFIX, optional_locks=False)
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError("curate: cannot list curation refs" + (f": {detail}" if detail else ""))
    return tuple(line for line in result.stdout.splitlines() if line)


def _read_name(root: Path, name: str) -> str | None:
    result = git.run(
        root, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", optional_locks=False
    )
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"curate: cannot read {name}" + (f": {detail}" if detail else ""))
    return result.stdout.strip()
