"""Tests that reading a host's SQLite store leaves its directory as it was."""

import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from kb.hosts import antigravity, goose

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "transcripts"


def antigravity_ids(root: Path) -> set[str]:
    metadata, error = antigravity.read_metadata(root)
    assert error is None
    return set(metadata)


def goose_ids(root: Path) -> set[str]:
    return {snapshot.session.id or "" for snapshot in goose.read(root)}


HOSTS = [
    pytest.param(
        antigravity.SUMMARIES_DB,
        FIXTURES / "antigravity" / "summaries.sql",
        "UPDATE conversation_summaries SET conversation_id = 'from-log' "
        "WHERE conversation_id = 'ag-main-1'",
        antigravity_ids,
        id="antigravity",
    ),
    pytest.param(
        goose.DATABASE,
        FIXTURES / "goose" / "sessions.sql",
        "UPDATE sessions SET id = 'from-log' WHERE id = '20261025_2'; "
        "UPDATE messages SET session_id = 'from-log' WHERE session_id = '20261025_2'",
        goose_ids,
        id="goose",
    ),
]


def inventory(root: Path) -> dict[str, bytes | None]:
    """Each file's name and bytes. The shared-memory index also holds locks, so only its name."""
    return {
        path.name: None if path.name.endswith("-shm") else path.read_bytes()
        for path in root.iterdir()
    }


@pytest.mark.parametrize("state", ["closed", "live", "log-without-index"])
@pytest.mark.parametrize(("name", "script", "logged", "read_ids"), HOSTS)
def test_reading_a_write_ahead_log_database_leaves_its_directory_unchanged(
    tmp_path: Path,
    state: str,
    name: str,
    script: Path,
    logged: str,
    read_ids: Callable[[Path], set[str]],
) -> None:
    root = tmp_path / "host"
    root.mkdir()
    with closing(sqlite3.connect(root / name)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.executescript(script.read_text(encoding="utf-8"))
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.executescript(logged)
        if state == "live":
            before = inventory(root)
            assert {f"{name}-wal", f"{name}-shm"} <= before.keys()
            found = read_ids(root)
            assert inventory(root) == before
        elif state == "log-without-index":
            crashed = tmp_path / "crashed"
            crashed.mkdir()
            for suffix in ("", "-wal"):
                shutil.copyfile(root / f"{name}{suffix}", crashed / f"{name}{suffix}")
            root = crashed
    if state != "live":
        before = inventory(root)
        expected = {name} if state == "closed" else {name, f"{name}-wal"}
        assert before.keys() == expected
        found = read_ids(root)
        assert inventory(root) == before
    assert "from-log" in found
