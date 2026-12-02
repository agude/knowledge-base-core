"""Isolate every test from the user's real configuration and content repository."""

import os
from collections.abc import Generator
from pathlib import Path

import pytest

PROCESS_HOME = Path(os.path.realpath(Path.home()))
# pytest's base temporary directory; on Windows it sits under the real home (AppData\Local\Temp).
_test_base: Path | None = None


@pytest.fixture(autouse=True, scope="session")
def _record_test_base(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Remember pytest's base temporary directory so the isolation guard can exempt it."""
    global _test_base
    _test_base = Path(os.path.realpath(tmp_path_factory.getbasetemp()))


def _under(path: Path, directory: Path) -> bool:
    return path == directory or directory in path.parents


def _assert_test_user_paths_are_isolated() -> None:
    """Refuse test commands that resolve user data, config, or caches under the process home.

    Paths inside pytest's own temporary directory are allowed even when it sits under the home.
    """
    environment = os.environ
    home = Path(
        environment.get("HOME") or environment.get("USERPROFILE") or str(Path.home())
    ).expanduser()
    paths = {
        "XDG_CACHE_HOME": Path(environment.get("XDG_CACHE_HOME") or home / ".cache"),
        "XDG_CONFIG_HOME": Path(environment.get("XDG_CONFIG_HOME") or home / ".config"),
        "XDG_DATA_HOME": Path(environment.get("XDG_DATA_HOME") or home / ".local" / "share"),
        "LOCALAPPDATA": Path(environment.get("LOCALAPPDATA") or home / "AppData" / "Local"),
        "APPDATA": Path(environment.get("APPDATA") or home / "AppData" / "Roaming"),
        "CLAUDE_CONFIG_DIR": Path(environment.get("CLAUDE_CONFIG_DIR") or home / ".claude"),
        "CODEX_HOME": Path(environment.get("CODEX_HOME") or home / ".codex"),
        "GOOSE_PATH_ROOT": Path(environment.get("GOOSE_PATH_ROOT") or home / ".goose"),
    }
    if content_root := environment.get("KB_CONTENT"):
        paths["KB_CONTENT"] = Path(content_root)

    for name, path in paths.items():
        resolved = Path(os.path.realpath(path.expanduser()))
        if _test_base is not None and _under(resolved, _test_base):
            continue
        if _under(resolved, PROCESS_HOME):
            raise AssertionError(f"{name} resolves under the test process home: {resolved}")


@pytest.fixture(autouse=True)
def isolated_user(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point user and transcript settings at empty temporary locations.

    A test that forgets to set up its own content repository then fails with "no content
    repository" instead of reading or writing the user's knowledge base. Transcript parser
    tests must opt into fixtures explicitly, and time-dependent tests must set KB_NOW.
    """
    home: Path = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / "xdg-cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "xdg-data"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "localappdata"))
    monkeypatch.setenv("APPDATA", str(home / "appdata"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(home / ".goose"))
    monkeypatch.delenv("KB_CONTENT", raising=False)
    monkeypatch.delenv("KB_NOW", raising=False)


# Windows refuses to create a symbolic link without Developer Mode or administrator
# rights, and reports ERROR_PRIVILEGE_NOT_HELD.
PRIVILEGE_NOT_HELD = 1314


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, None, None]:
    """Guard user paths and skip symlink tests unsupported by this Windows machine."""
    _assert_test_user_paths_are_isolated()
    try:
        return (yield)
    except OSError as error:
        if getattr(error, "winerror", None) == PRIVILEGE_NOT_HELD:
            pytest.skip("creating a symbolic link needs Developer Mode on Windows")
        raise
    finally:
        _assert_test_user_paths_are_isolated()
