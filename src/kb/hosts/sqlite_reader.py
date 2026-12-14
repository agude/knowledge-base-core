"""Open a host's SQLite database for reading without changing its directory.

A read-only connection to a write-ahead-log database still creates the missing -wal and -shm
files beside it. Those files belong to the host, and kb only reads a host's store. Each way of
opening a database here keeps SQLite's isolation: a reader sees committed rows or an error.
"""

import shutil
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3

# The file header's read and write versions, which are both 2 in write-ahead-log mode.
VERSION_OFFSET = 18
LOG_VERSIONS = b"\x02\x02"


@contextmanager
def read_transaction(database: Path) -> Iterator["sqlite3.Connection"]:
    """A connection in one read transaction, so every query sees the same snapshot.

    Raises ImportError when this Python has no sqlite3 module, and sqlite3.Error or OSError when
    the database cannot be read. A database that a host changed during an unlocked read raises
    sqlite3.OperationalError when the block ends, so use no row before then.
    """
    # SQLite keeps the log beside the real file, not beside a link to it.
    database = database.resolve()
    log = Path(f"{database}-wal")
    if not _uses_log(database):
        # A rollback-journal database has no files to create, and its locks hide open writes.
        with _transaction(database, "mode=ro") as connection:
            yield connection
        return
    before = _identity(database)
    if not log.exists():
        # The host is closed, and the file holds everything. immutable stops SQLite from creating
        # the log, but it also takes no lock, so a host that starts now can change the file.
        with _transaction(database, "mode=ro&immutable=1") as connection:
            yield connection
        _require_unchanged(database, before)
    elif Path(f"{database}-shm").exists():
        with _transaction(database, "mode=ro") as connection:
            yield connection
    else:
        # The host left a log without its index, as after a crash. SQLite must build the index to
        # read the log, so it does that beside a private copy.
        with tempfile.TemporaryDirectory(prefix="kb-sqlite-") as directory:
            log_before = _identity(log)
            copy = Path(directory) / "copy.db"
            shutil.copyfile(database, copy)
            shutil.copyfile(log, f"{copy}-wal")
            _require_unchanged(database, before)
            _require_unchanged(log, log_before)
            with _transaction(copy, "mode=ro") as connection:
                yield connection


@contextmanager
def _transaction(database: Path, options: str) -> Iterator["sqlite3.Connection"]:
    # Imported here, so a Python built without sqlite3 still runs kb for the other hosts.
    import sqlite3

    uri = f"{database.as_uri()}?{options}"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as connection:
        connection.execute("BEGIN")
        yield connection


def _uses_log(database: Path) -> bool:
    """Whether the database is in write-ahead-log mode, which its header records."""
    with database.open("rb") as handle:
        handle.seek(VERSION_OFFSET)
        return handle.read(len(LOG_VERSIONS)) == LOG_VERSIONS


def _identity(path: Path) -> tuple[int, int, int, int]:
    """What changes when a file is replaced or written."""
    status = path.stat()
    return status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns


def _require_unchanged(path: Path, before: tuple[int, int, int, int]) -> None:
    import sqlite3

    if _identity(path) != before:
        raise sqlite3.OperationalError("the database changed while it was read")
