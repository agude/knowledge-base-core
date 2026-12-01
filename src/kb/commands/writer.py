"""Set up a curation writer and report errors consistently."""

import os
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path

from kb import lock
from kb.args import Spec
from kb.context import load
from kb.errors import KbError


@dataclass(frozen=True)
class Writer:
    root: Path
    directory: Path
    wait: int

    def locked(self) -> AbstractContextManager[None]:
        return lock.write_lock(self.directory, self.wait, lock.default_backend(sys.platform))


@contextmanager
def repository(spec: Spec, who: str) -> Iterator[Writer]:
    """Resolve the repository and handle errors from preparation and mutation."""
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise spec.usage_error() from None
    try:
        root = load(os.environ, sys.platform, Path.home()).root
        yield Writer(root, lock.git_dir(root, who), wait)
    except lock.LockBusy as busy:
        raise KbError(
            f"{who}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except KbError as error:
        if str(error).startswith((f"{who}:", "Usage:")):
            raise
        raise KbError(f"{who}: {error}") from error
    except (OSError, RuntimeError, ValueError) as error:
        raise KbError(f"{who}: {error}") from error


def run_locked(spec: Spec, who: str, action: Callable[[Path, Path], str]) -> int:
    with repository(spec, who) as target, target.locked():
        report = action(target.root, target.directory)
    sys.stdout.write(report + "\n")
    return 0
