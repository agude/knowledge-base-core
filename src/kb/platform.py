"""Operating-system specifics for configuration, caches, sessions, and scheduling.

Each function takes the platform name and the environment as arguments, so
every branch can be tested on any machine.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

LINUX = "linux"
MACOS = "darwin"
WINDOWS = "win32"
# The dotfiles install the macOS LaunchAgent under this label.
LAUNCH_AGENT = "com.agude.kb-sync"


def config_file(environ: Mapping[str, str], platform: str, home: Path) -> Path:
    """The config file: under XDG_CONFIG_HOME if set, else LOCALAPPDATA on Windows, else ~/.config."""
    xdg = environ.get("XDG_CONFIG_HOME", "")
    if xdg:
        return Path(xdg) / "kb" / "config.toml"
    if platform == WINDOWS:
        return _local_app_data(environ, home) / "kb" / "config.toml"
    return home / ".config" / "kb" / "config.toml"


def cache_directory(environ: Mapping[str, str], platform: str, home: Path) -> Path:
    """The kb cache directory under absolute XDG_CACHE_HOME or the platform's default."""
    xdg = environ.get("XDG_CACHE_HOME", "")
    if _absolute(xdg, platform):
        return Path(xdg) / "kb"
    if platform == WINDOWS:
        return _local_app_data(environ, home) / "kb" / "cache"
    return home / ".cache" / "kb"


def _local_app_data(environ: Mapping[str, str], home: Path) -> Path:
    local = environ.get("LOCALAPPDATA", "")
    return Path(local) if local else home / "AppData" / "Local"


@dataclass(frozen=True)
class TranscriptRoots:
    """Where each host keeps its transcripts, as its parser in kb.hosts takes the path.

    antigravity holds each application data root, which has the summaries database beside the
    brain directory of transcripts.
    """

    claude: Path
    codex: Path
    goose: Path
    antigravity: tuple[Path, ...]


def transcript_roots(environ: Mapping[str, str], platform: str, home: Path) -> TranscriptRoots:
    """Each host's transcript root, from its environment variable or its default under home."""
    return TranscriptRoots(
        claude=claude_home(environ, home) / "projects",
        codex=codex_home(environ, home) / "sessions",
        goose=goose_sessions(environ, platform, home),
        antigravity=antigravity_roots(environ, home),
    )


def claude_home(environ: Mapping[str, str], home: Path) -> Path:
    """Claude Code's configuration directory."""
    return _host_root(environ, "CLAUDE_CONFIG_DIR", home / ".claude")


def codex_home(environ: Mapping[str, str], home: Path) -> Path:
    """Codex's configuration directory."""
    return _host_root(environ, "CODEX_HOME", home / ".codex")


def antigravity_roots(environ: Mapping[str, str], home: Path) -> tuple[Path, ...]:
    """The application data roots of the Antigravity app, its CLI, and T3 Code.

    T3 Code runs Antigravity in a private profile for each account that it adds, so its roots
    are the ones that exist. ANTIGRAVITY_APP_DATA_DIR moves only the app's root.
    """
    gemini = home / ".gemini"
    t3_code = _host_root(environ, "T3CODE_HOME", home / ".t3")
    profiles = t3_code / "userdata" / "providers" / "antigravity"
    roots = (
        _host_root(environ, "ANTIGRAVITY_APP_DATA_DIR", gemini / "antigravity"),
        gemini / "antigravity-cli",
        *sorted(profiles.glob("*/antigravity-acp")),
    )
    return tuple(dict.fromkeys(roots))


def antigravity_home(environ: Mapping[str, str], home: Path) -> Path | None:
    """Antigravity's global configuration directory, or None where Antigravity has not run.

    An application data root shows that Antigravity has run. ~/.gemini alone does not, because
    Gemini CLI also creates it. T3 Code's profiles link to the configuration in ~/.gemini.
    """
    if any(root.is_dir() for root in antigravity_roots(environ, home)):
        return home / ".gemini"
    return None


def _host_root(environ: Mapping[str, str], name: str, default: Path) -> Path:
    value = environ.get(name, "")
    return Path(value).expanduser() if value else default


def goose_sessions(environ: Mapping[str, str], platform: str, home: Path) -> Path:
    """Goose's sessions directory, which holds its session database, found as Goose finds it.

    An absolute GOOSE_PATH_ROOT holds Goose's data on every platform. Otherwise the data is in
    APPDATA on Windows, and in an absolute XDG_DATA_HOME or ~/.local/share elsewhere. Goose
    ignores a relative GOOSE_PATH_ROOT or XDG_DATA_HOME.
    """
    root = environ.get("GOOSE_PATH_ROOT", "")
    if root and _absolute(root, platform):
        return Path(root) / "data" / "sessions"
    if platform == WINDOWS:
        roaming = environ.get("APPDATA", "")
        base = Path(roaming) if roaming else home / "AppData" / "Roaming"
        return base / "Block" / "goose" / "data" / "sessions"
    data = environ.get("XDG_DATA_HOME", "")
    base = Path(data) if data and _absolute(data, platform) else home / ".local" / "share"
    return base / "goose" / "sessions"


def _absolute(path: str, platform: str) -> bool:
    """Whether a path is absolute on the platform, which need not be this machine's."""
    pure = PureWindowsPath(path) if platform == WINDOWS else PurePosixPath(path)
    return pure.is_absolute()


def scheduler_commands(platform: str) -> tuple[tuple[str, ...], ...] | None:
    """The argument lists that ask about the scheduled kb sync, or None where kb does not check.

    Linux asks systemd's user instance whether kb-sync.timer is enabled and active. macOS
    asks launchd for the kb-sync LaunchAgent, which prints nothing when the agent is not
    loaded. Windows asks Task Scheduler for the kb-sync task's state; the state names are not
    localized, and a missing task prints nothing.
    """
    if platform == LINUX:
        return (
            ("systemctl", "--user", "is-enabled", "kb-sync.timer"),
            ("systemctl", "--user", "is-active", "kb-sync.timer"),
        )
    if platform == MACOS:
        return (("launchctl", "list", LAUNCH_AGENT),)
    if platform == WINDOWS:
        query = "(Get-ScheduledTask -TaskName 'kb-sync' -ErrorAction Stop).State"
        return (("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query),)
    return None
