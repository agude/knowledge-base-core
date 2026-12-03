"""Per-clone Git refs for the bases used to check curation batches."""

from pathlib import Path

from kb import curation, git
from kb.errors import KbError

PREFIX = "refs/kb/curate"


def _base_ref(run_id: str) -> str:
    curation.validate_run_id(run_id)
    return f"{PREFIX}/{run_id}/base"


def read_base(root: Path, run_id: str) -> str | None:
    """Return the recorded batch base if it exists."""
    name = _base_ref(run_id)
    result = git.run(
        root, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", optional_locks=False
    )
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(f"curate: cannot read {name}" + (f": {detail}" if detail else ""))
    return result.stdout.strip()


def write_base(root: Path, run_id: str, commit: str) -> None:
    """Record the base used to check the batch for overlapping edits."""
    name = _base_ref(run_id)
    if not curation.is_commit_id(commit):
        raise KbError(f"curate: invalid commit for {name}: {commit}")
    if not git.commit_exists(root, commit):
        raise KbError(f"curate: commit is unavailable for {name}: {commit}")
    _update(root, run_id, name, commit, action="update")


def delete(root: Path, run_id: str) -> None:
    """Remove the batch's base ref if it exists."""
    commit = read_base(root, run_id)
    if commit is not None:
        _update(root, run_id, "-d", _base_ref(run_id), commit, action="remove")


def _update(root: Path, run_id: str, *words: str, action: str) -> None:
    result = git.run(root, "update-ref", *words, optional_locks=False)
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError(
            f"curate: cannot {action} base ref for batch {run_id}"
            + (f": {detail}" if detail else "")
        )


def refs(root: Path) -> tuple[str, ...]:
    """List the batch base refs for doctor checks."""
    result = git.run(
        root, "for-each-ref", "--format=%(refname)", f"{PREFIX}/*/base", optional_locks=False
    )
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError("curate: cannot list curation refs" + (f": {detail}" if detail else ""))
    return tuple(result.stdout.splitlines())
