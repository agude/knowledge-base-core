"""Tests for the config file and Goose session locations, and the scheduler query, per platform."""

from pathlib import Path

import pytest

from kb import platform

HOME = Path("/home/tester")


def test_xdg_config_home_wins_on_every_platform() -> None:
    environ = {"XDG_CONFIG_HOME": "/xdg", "LOCALAPPDATA": "C:/local"}
    assert platform.config_file(environ, platform.WINDOWS, HOME) == Path("/xdg/kb/config.toml")
    assert platform.config_file(environ, "linux", HOME) == Path("/xdg/kb/config.toml")


@pytest.mark.parametrize("name", ["linux", "darwin"])
def test_posix_systems_use_dot_config(name: str) -> None:
    assert platform.config_file({}, name, HOME) == HOME / ".config" / "kb" / "config.toml"


def test_an_empty_xdg_config_home_is_unset() -> None:
    assert platform.config_file({"XDG_CONFIG_HOME": ""}, "linux", HOME) == (
        HOME / ".config" / "kb" / "config.toml"
    )


def test_windows_uses_localappdata() -> None:
    environ = {"LOCALAPPDATA": r"C:\Users\tester\AppData\Local"}
    expected = Path(r"C:\Users\tester\AppData\Local") / "kb" / "config.toml"
    assert platform.config_file(environ, platform.WINDOWS, HOME) == expected


def test_windows_without_localappdata_falls_back_under_home() -> None:
    assert platform.config_file({}, platform.WINDOWS, HOME) == (
        HOME / "AppData" / "Local" / "kb" / "config.toml"
    )


@pytest.mark.parametrize(
    ("name", "xdg"), [("linux", "/xdg-cache"), (platform.WINDOWS, "C:/xdg-cache")]
)
def test_an_absolute_xdg_cache_home_takes_precedence(name: str, xdg: str) -> None:
    environ = {"XDG_CACHE_HOME": xdg, "LOCALAPPDATA": "C:/local"}
    assert platform.cache_directory(environ, name, HOME) == Path(xdg) / "kb"


@pytest.mark.parametrize("xdg", ["", "relative"])
def test_posix_cache_defaults_to_dot_cache(xdg: str) -> None:
    assert platform.cache_directory({"XDG_CACHE_HOME": xdg}, "linux", HOME) == (
        HOME / ".cache" / "kb"
    )


def test_windows_cache_uses_localappdata_or_the_local_home_directory() -> None:
    environ = {"LOCALAPPDATA": "C:/local"}
    assert platform.cache_directory(environ, platform.WINDOWS, HOME) == Path("C:/local/kb/cache")
    assert platform.cache_directory({}, platform.WINDOWS, HOME) == (
        HOME / "AppData" / "Local" / "kb" / "cache"
    )


@pytest.mark.parametrize("name", ["linux", "darwin", platform.WINDOWS])
def test_an_absolute_goose_path_root_holds_the_sessions_on_every_platform(name: str) -> None:
    root = "C:/goose" if name == platform.WINDOWS else "/goose"
    environ = {"GOOSE_PATH_ROOT": root, "XDG_DATA_HOME": "/xdg-data", "APPDATA": "C:/roaming"}
    assert platform.goose_sessions(environ, name, HOME) == Path(root) / "data" / "sessions"


@pytest.mark.parametrize("name", ["linux", "darwin"])
def test_posix_goose_sessions_follow_xdg_data_home_or_dot_local_share(name: str) -> None:
    assert platform.goose_sessions({"XDG_DATA_HOME": "/xdg-data"}, name, HOME) == Path(
        "/xdg-data/goose/sessions"
    )
    assert platform.goose_sessions({}, name, HOME) == HOME / ".local" / "share" / "goose" / (
        "sessions"
    )


def test_goose_ignores_a_relative_path_root_or_data_home() -> None:
    environ = {"GOOSE_PATH_ROOT": "relative", "XDG_DATA_HOME": "data"}
    assert platform.goose_sessions(environ, "linux", HOME) == (
        HOME / ".local" / "share" / "goose" / "sessions"
    )
    assert platform.goose_sessions({"GOOSE_PATH_ROOT": "/goose"}, platform.WINDOWS, HOME) == (
        HOME / "AppData" / "Roaming" / "Block" / "goose" / "data" / "sessions"
    )


def test_windows_goose_sessions_are_under_appdata() -> None:
    environ = {"APPDATA": r"C:\Users\tester\AppData\Roaming", "XDG_DATA_HOME": "/xdg-data"}
    expected = Path(r"C:\Users\tester\AppData\Roaming") / "Block" / "goose" / "data"
    assert platform.goose_sessions(environ, platform.WINDOWS, HOME) == expected / "sessions"


def test_linux_asks_systemd_about_the_timer() -> None:
    commands = platform.scheduler_commands(platform.LINUX)
    assert commands == (
        ("systemctl", "--user", "is-enabled", "kb-sync.timer"),
        ("systemctl", "--user", "is-active", "kb-sync.timer"),
    )


def test_windows_asks_task_scheduler_for_the_task_state() -> None:
    commands = platform.scheduler_commands(platform.WINDOWS)
    assert commands is not None
    ((program, *arguments),) = commands
    assert program == "powershell.exe"
    assert arguments[-1] == "(Get-ScheduledTask -TaskName 'kb-sync' -ErrorAction Stop).State"


def test_macos_asks_launchd_about_the_launch_agent() -> None:
    commands = platform.scheduler_commands(platform.MACOS)
    assert commands == (("launchctl", "list", "com.agude.kb-sync"),)


def test_other_platforms_have_no_scheduler_query() -> None:
    assert platform.scheduler_commands("freebsd14") is None


@pytest.mark.parametrize("name", [platform.LINUX, platform.MACOS, platform.WINDOWS])
def test_transcript_roots_default_to_each_hosts_home_directory(name: str) -> None:
    assert platform.transcript_roots({}, name, HOME) == platform.TranscriptRoots(
        claude=HOME / ".claude" / "projects",
        codex=HOME / ".codex" / "sessions",
        goose=platform.goose_sessions({}, name, HOME),
        antigravity=(
            HOME / ".gemini" / "antigravity",
            HOME / ".gemini" / "antigravity-cli",
        ),
    )


def test_each_transcript_root_follows_its_own_environment_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    environ = {
        "CLAUDE_CONFIG_DIR": "/claude",
        "CODEX_HOME": "~/codex",
        "GOOSE_PATH_ROOT": "/goose",
        "ANTIGRAVITY_APP_DATA_DIR": "/antigravity",
    }

    assert platform.transcript_roots(environ, "linux", HOME) == platform.TranscriptRoots(
        claude=Path("/claude/projects"),
        codex=tmp_path / "codex" / "sessions",
        goose=Path("/goose/data/sessions"),
        antigravity=(Path("/antigravity"), HOME / ".gemini" / "antigravity-cli"),
    )


@pytest.mark.parametrize("moved", [False, True])
def test_antigravity_roots_include_each_t3_code_profile(tmp_path: Path, moved: bool) -> None:
    t3_home = tmp_path / "moved" if moved else tmp_path / ".t3"
    environ = {"T3CODE_HOME": str(t3_home)} if moved else {}
    profiles = t3_home / "userdata" / "providers" / "antigravity"
    first = profiles / "account-a" / "antigravity-acp"
    second = profiles / "account-b" / "antigravity-acp"
    second.mkdir(parents=True)
    first.mkdir(parents=True)
    (profiles / "never-started").mkdir()

    assert platform.antigravity_roots(environ, tmp_path) == (
        tmp_path / ".gemini" / "antigravity",
        tmp_path / ".gemini" / "antigravity-cli",
        first,
        second,
    )


def test_an_app_data_dir_that_names_the_cli_root_is_read_once(tmp_path: Path) -> None:
    cli = tmp_path / ".gemini" / "antigravity-cli"
    environ = {"ANTIGRAVITY_APP_DATA_DIR": str(cli)}
    assert platform.antigravity_roots(environ, tmp_path) == (cli,)


def test_a_t3_code_profile_shows_that_antigravity_has_run(tmp_path: Path) -> None:
    (tmp_path / ".gemini").mkdir()
    assert platform.antigravity_home({}, tmp_path) is None
    profile = tmp_path / ".t3" / "userdata" / "providers" / "antigravity" / "account"
    (profile / "antigravity-acp").mkdir(parents=True)
    assert platform.antigravity_home({}, tmp_path) == tmp_path / ".gemini"
