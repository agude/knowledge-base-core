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
        isolated.setattr(conftest, "_test_base", (tmp_path / "pytest-base").resolve())
        isolated.setenv("HOME", str(tmp_path / "isolated-home"))
        isolated.setenv("XDG_CACHE_HOME", str(process_home / ".cache"))

        with pytest.raises(
            AssertionError, match="XDG_CACHE_HOME resolves under the test process home"
        ):
            conftest._assert_test_user_paths_are_isolated()


def test_user_path_guard_allows_pytest_temporary_directories_under_the_process_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows keeps the temporary directory under the home, in AppData\\Local\\Temp."""
    process_home = (tmp_path / "process-home").resolve()
    base = process_home / "AppData" / "Local" / "Temp" / "pytest-of-user"
    isolated_home = base / "home0"
    isolated_home.mkdir(parents=True)

    with monkeypatch.context() as isolated:
        isolated.setattr(conftest, "PROCESS_HOME", process_home)
        isolated.setattr(conftest, "_test_base", base)
        for name in ("HOME", "USERPROFILE"):
            isolated.setenv(name, str(isolated_home))
        for name, child in (
            ("XDG_CACHE_HOME", "xdg-cache"),
            ("XDG_CONFIG_HOME", "xdg"),
            ("XDG_DATA_HOME", "xdg-data"),
            ("LOCALAPPDATA", "localappdata"),
            ("APPDATA", "appdata"),
            ("CLAUDE_CONFIG_DIR", ".claude"),
            ("CODEX_HOME", ".codex"),
            ("GOOSE_PATH_ROOT", ".goose"),
        ):
            isolated.setenv(name, str(isolated_home / child))

        conftest._assert_test_user_paths_are_isolated()

        isolated.setenv("APPDATA", str(process_home / "AppData" / "Roaming"))
        with pytest.raises(AssertionError, match="APPDATA resolves under the test process home"):
            conftest._assert_test_user_paths_are_isolated()
