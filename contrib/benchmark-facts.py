"""Time a synthetic fact store in a temporary Git repository.

Run with uv run --locked python contrib/benchmark-facts.py 18000 90000 180000.
The fixture has one open delivery per ten records. No real content is read.
"""

import argparse
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from time import perf_counter

from kb import facts, snapshot


def measure(label: str, operation: Callable[[], object]) -> None:
    start = perf_counter()
    operation()
    print(f"{label:<24} {perf_counter() - start:.3f} s", flush=True)


def populate(root: Path, count: int) -> None:
    for folder in (facts.OPEN, facts.ARCHIVED):
        (root / folder).mkdir(parents=True)
    for index in range(count):
        archived = index % 10 != 0
        fact = facts.Fact(
            id=f"20261222-{index:016x}",
            created="2026-12-22",
            batch="20261222T010000-aaaa1111",
            sources=("observations/archived/example.md",),
            basis="observed",
            target="wiki",
            claim=f"# Example {index}\n\n" + "A synthetic claim. " * 8,
            outcome="duplicate" if archived else "",
            destination="knowledge/a.md#1" if archived else "",
            settled="2026-12-22" if archived else "",
        )
        (root / fact.path).write_bytes(fact.render().encode())


def benchmark(directory: Path, count: int) -> None:
    root = directory / "repo"
    root.mkdir()

    def git(*words: str) -> None:
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *words,
            ],
            cwd=root,
            check=True,
            stdout=subprocess.DEVNULL,
        )

    print(f"{count} facts", flush=True)
    git("init", "-q", "-b", "main")
    measure("Write records", lambda: populate(root, count))
    measure("Stage", lambda: git("add", "facts"))
    measure("Commit", lambda: git("commit", "-q", "-m", "Generate synthetic claims"))
    measure("Status", lambda: git("status", "--porcelain"))
    measure("List open", lambda: list(facts.records(root, facts.OPEN)))
    measure(
        "Validate worktree",
        lambda: facts.validate_graph(
            [*facts.records(root, facts.OPEN), *facts.records(root, facts.ARCHIVED)]
        ),
    )
    measure(
        "Read and validate index",
        lambda: facts.validate_graph(facts.snapshot_records(snapshot.read_index(root))),
    )
    measure(
        "Checkout",
        lambda: git("checkout-index", "-a", "--prefix=" + str(directory / "checkout") + "/"),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sizes", nargs="+", type=int)
    for size in parser.parse_args().sizes:
        if size < 1:
            parser.error("Supply positive record counts")
        with tempfile.TemporaryDirectory() as temporary:
            benchmark(Path(temporary), size)
