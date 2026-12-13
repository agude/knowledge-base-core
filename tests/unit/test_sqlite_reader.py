"""Tests that reading a host's SQLite store leaves its directory as it was."""

import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from kb.hosts import antigravity, goose
from kb.hosts.sqlite_reader import read_transaction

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


@pytest.mark.parametrize(("name", "script", "logged", "read_ids"), HOSTS)
def test_a_linked_database_is_read_with_the_log_beside_its_target(
    tmp_path: Path,
    name: str,
    script: Path,
    logged: str,
    read_ids: Callable[[Path], set[str]],
) -> None:
    target = tmp_path / "target"
    linked = tmp_path / "linked"
    target.mkdir()
    linked.mkdir()
    (linked / name).symlink_to(target / name)
    with closing(sqlite3.connect(target / name)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.executescript(script.read_text(encoding="utf-8"))
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.executescript(logged)

        assert "from-log" in read_ids(linked)
    assert [path.name for path in linked.iterdir()] == [name]


def spill_an_open_write(database: Path) -> sqlite3.Connection:
    """Leave an uncommitted update in the database file, as a large open transaction does."""
    writer = sqlite3.connect(database, isolation_level=None)
    writer.execute("CREATE TABLE host (name text, padding text)")
    writer.executemany("INSERT INTO host VALUES ('committed', ?)", [("x" * 3000,)] * 200)
    writer.execute("PRAGMA cache_size=2")
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE host SET name = 'uncommitted', padding = padding || 'y'")
    assert b"uncommitted" in database.read_bytes()
    return writer


def test_a_write_that_is_not_committed_is_never_returned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "host.db"
    real_connect = sqlite3.connect
    with closing(spill_an_open_write(database)) as writer:
        crashed = tmp_path / "crashed"
        crashed.mkdir()
        for suffix in ("", "-journal"):
            shutil.copyfile(f"{database}{suffix}", crashed / f"host.db{suffix}")

        # SQLite waits five seconds for a lock by default.
        def connect_without_waiting(
            path: str, *, uri: bool, isolation_level: None
        ) -> sqlite3.Connection:
            return real_connect(path, timeout=0, uri=uri, isolation_level=isolation_level)

        monkeypatch.setattr(sqlite3, "connect", connect_without_waiting)
        before = inventory(crashed)
        for path in (database, crashed / "host.db"):
            with pytest.raises(sqlite3.Error), read_transaction(path) as connection:
                connection.execute("SELECT DISTINCT name FROM host").fetchall()
        assert inventory(crashed) == before
        writer.execute("ROLLBACK")

    with read_transaction(database) as connection:
        assert connection.execute("SELECT DISTINCT name FROM host").fetchall() == [("committed",)]


def test_a_closed_database_that_changes_during_the_read_is_an_error(tmp_path: Path) -> None:
    database = tmp_path / "host.db"
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE host (name text)")

    with (
        pytest.raises(sqlite3.OperationalError, match="changed while it was read"),
        read_transaction(database),
        closing(sqlite3.connect(database)) as writer,
    ):
        writer.execute("CREATE TABLE added (name text)")


def test_a_log_that_changes_while_it_is_copied_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.db"
    database = tmp_path / "host.db"
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE host (name text)")
        shutil.copyfile(source, database)
        shutil.copyfile(f"{source}-wal", f"{database}-wal")
    real_copy = shutil.copyfile

    def copy_then_append(original: Path, copy: Path) -> None:
        real_copy(original, copy)
        with Path(f"{database}-wal").open("ab") as log:
            log.write(b"more")

    monkeypatch.setattr(shutil, "copyfile", copy_then_append)

    with (
        pytest.raises(sqlite3.OperationalError, match="changed while it was read"),
        read_transaction(database),
    ):
        pytest.fail("the copy must be refused before any read")
