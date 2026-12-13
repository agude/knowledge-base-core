"""Open a host's SQLite database for reading without changing its directory.

A read-only connection to a write-ahead-log database still creates the missing -wal and -shm
files beside it. Those files belong to the host, and kb only reads a host's store.
"""

import shutil
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3


@contextmanager
def read_transaction(database: Path) -> Iterator["sqlite3.Connection"]:
    """A connection in one read transaction, so every query sees the same snapshot.

    Raises ImportError when this Python has no sqlite3 module, and sqlite3.Error or OSError when
    the database cannot be read.
    """
    log = Path(f"{database}-wal")
    if not log.exists():
        # Without a log, the database file holds everything. immutable stops SQLite from
        # creating one, and it also lets a read-only directory work.
        with _transaction(database, "mode=ro&immutable=1") as connection:
            yield connection
    elif Path(f"{database}-shm").exists():
        with _transaction(database, "mode=ro") as connection:
            yield connection
    else:
        # The host left a log without its index, as after a crash. SQLite must build the index to
        # read the log, so it does that beside a private copy.
        with tempfile.TemporaryDirectory(prefix="kb-sqlite-") as directory:
            copy = Path(directory) / "copy.db"
            shutil.copyfile(database, copy)
            shutil.copyfile(log, f"{copy}-wal")
            with _transaction(copy, "mode=ro") as connection:
                yield connection


@contextmanager
def _transaction(database: Path, options: str) -> Iterator["sqlite3.Connection"]:
    # Imported here, so a Python built without sqlite3 still runs kb for the other hosts.
    import sqlite3

    uri = f"{database.resolve().as_uri()}?{options}"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as connection:
        connection.execute("BEGIN")
        yield connection
