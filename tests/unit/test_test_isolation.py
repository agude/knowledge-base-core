"""Tests for the guard that keeps test user paths outside the real home."""

from pathlib import Path

import pytest

from tests import conftest


def test_user_path_guard_rejects_a_cache_under_the_process_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process_home = tmp_path / "process-home"
    process_home.mkdir()

    with monkeypatch.context() as isolated:
        isolated.setattr(conftest, "PROCESS_HOME", process_home.resolve())
        isolated.setenv("HOME", str(tmp_path / "isolated-home"))
        isolated.setenv("XDG_CACHE_HOME", str(process_home / ".cache"))

        with pytest.raises(
            AssertionError, match="XDG_CACHE_HOME resolves under the test process home"
        ):
            conftest._assert_test_user_paths_are_isolated()
