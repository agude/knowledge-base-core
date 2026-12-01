"""Runs kb as a process against a copy of the content fixture.

Tests in this package import nothing from kb. They check stdout, stderr, and
the exit status.
"""

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

FIXTURE_CONTENT = Path(__file__).resolve().parents[1] / "fixtures" / "content"
FIXTURE_TRANSCRIPTS = Path(__file__).resolve().parents[1] / "fixtures" / "transcripts"
TODAY = "2026-10-26"
NOW = "2026-10-26T12:00:00Z"
# Git reads no user or system configuration, and every commit gets this identity.
GIT_ISOLATION = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_COMMITTER_NAME": "Test Committer",
    "GIT_COMMITTER_EMAIL": "committer@example.invalid",
}
HOLD_KERNEL_LOCK = (
    "import os, sys\n"
    "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
    "if sys.platform == 'win32':\n"
    " import msvcrt\n"
    " if os.fstat(fd).st_size == 0: os.write(fd, b'0')\n"
    " os.lseek(fd, 0, os.SEEK_SET)\n"
    " msvcrt.locking(fd, msvcrt.LK_LOCK, 1)\n"
    "else:\n"
    " import fcntl\n"
    " fcntl.flock(fd, fcntl.LOCK_EX)\n"
    "print('locked', flush=True)\n"
    "sys.stdin.read()\n"
)


def coverage_environment() -> dict[str, str]:
    """Carry coverage's serialized configuration and optional core into isolated children."""
    return {
        name: os.environ[name]
        for name in ("COVERAGE_PROCESS_CONFIG", "COVERAGE_CORE")
        if name in os.environ
    }


def run_git(repo: Path, *args: str) -> str:
    """Run git in repo, isolated from the user's configuration, and return its stdout.

    Raises CalledProcessError when git exits non-zero.
    """
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(repo),
            **GIT_ISOLATION,
            **coverage_environment(),
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=60,
    )
    return result.stdout


def kb_executable(directory: Path) -> Path:
    """A kb program in directory that runs this interpreter's kb, as an install would provide.

    On POSIX it is a sh script. On Windows it is a copy of the environment's kb.exe launcher,
    which Windows and Git for Windows' sh can both run.
    """
    directory.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        path = directory / "kb.exe"
        shutil.copyfile(Path(sys.executable).with_name("kb.exe"), path)
        return path
    path = directory / "kb"
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m kb "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


def toml_path(path: Path) -> str:
    """A path as kb setup writes it: a TOML basic string with the platform's separators."""
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


@dataclass(frozen=True)
class Kb:
    """One test's kb: a home directory, a content repository, and a fixed clock."""

    home: Path
    content: Path
    origin: Path | None = None

    @property
    def claude_config_dir(self) -> Path:
        """The isolated Claude transcript root passed to kb subprocesses."""
        return self.home / ".claude"

    @property
    def codex_home(self) -> Path:
        """The isolated Codex transcript root passed to kb subprocesses."""
        return self.home / ".codex"

    @property
    def goose_root(self) -> Path:
        """The isolated Goose path root passed to kb subprocesses; sessions live under it."""
        return self.home / ".goose"

    @property
    def config_file(self) -> Path:
        """The isolated config file read through XDG_CONFIG_HOME."""
        return self.home / "xdg" / "kb" / "config.toml"

    def environment(self, overrides: Mapping[str, str | None]) -> dict[str, str]:
        """The process environment; a None override removes the variable."""
        env = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "PATH": os.environ.get("PATH", ""),
            "XDG_CONFIG_HOME": str(self.home / "xdg"),
            "XDG_CACHE_HOME": str(self.home / "xdg-cache"),
            "KB_CONTENT": str(self.content),
            "KB_TODAY": TODAY,
            "KB_NOW": NOW,
            "KB_LOCK_WAIT": "1",
            "CLAUDE_CONFIG_DIR": str(self.claude_config_dir),
            "CODEX_HOME": str(self.codex_home),
            "GOOSE_PATH_ROOT": str(self.goose_root),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONIOENCODING": "utf-8",
            **GIT_ISOLATION,
            **coverage_environment(),
        }
        for name, value in overrides.items():
            if value is None:
                env.pop(name, None)
            else:
                env[name] = value
        return env

    def __call__(
        self,
        *args: str,
        env: Mapping[str, str | None] | None = None,
        stdin: str | None = None,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run `kb ARGS` and capture its output. The working directory defaults to home."""
        return subprocess.run(
            [sys.executable, "-m", "kb", *args],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            cwd=self.home if cwd is None else cwd,
            env=self.environment(env or {}),
            timeout=60,
        )

    def git(self, *args: str) -> str:
        """Run git in the content repository and return its stdout."""
        return run_git(self.content, *args)


def link_fixture_pages(kb: Kb) -> None:
    """Give each fixture page an inbound link for tests of other lint rules."""
    knowledge = kb.content / "knowledge"
    index = knowledge / "index.md"
    links = [
        f"- [Page](<{path.relative_to(knowledge).as_posix()}>)\n"
        for path in sorted(knowledge.rglob("*.md"))
        if path != index
    ]
    index.write_text(
        "---\ntitle: Wiki index\nupdated: 2026-10-20\n---\n# Wiki index\n\n" + "".join(links),
        encoding="utf-8",
    )


def skill_paths(kb: Kb) -> list[Path]:
    """The Claude Code and Codex skill paths in setup's install order."""
    return [kb.home / ".claude" / "skills" / name for name in ("knowledge-base", "curate")] + [
        kb.home / ".agents" / "skills" / name for name in ("knowledge-base", "curate")
    ]


def skill_lines(kb: Kb, state: str) -> str:
    """The four skill report lines in setup's install order."""
    return "".join(f"Skill: {state} {path}\n" for path in skill_paths(kb))


def make_kb(root: Path) -> Kb:
    """A kb whose home and content repository live under root."""
    home = root / "home"
    (home / "xdg").mkdir(parents=True)
    (home / ".claude").mkdir()
    (home / ".codex").mkdir()
    content = root / "content"
    shutil.copytree(FIXTURE_CONTENT, content)
    return Kb(home=home, content=content)


def make_git_kb(root: Path) -> Kb:
    """A kb whose content repository is a git repository with the fixture as its only commit."""
    kb = make_kb(root)
    run_git(kb.content, "init", "-q", "-b", "main")
    run_git(kb.content, "add", "--all")
    run_git(kb.content, "commit", "-q", "-m", "Import the content fixture")
    return kb


def make_subdirectory_kb(kb: Kb, name: str = "content") -> Kb:
    """Commit a second content fixture under the repository and return it as the content root."""
    content = kb.content / name
    shutil.copytree(FIXTURE_CONTENT, content)
    run_git(kb.content, "add", "--", name)
    run_git(kb.content, "commit", "-q", "-m", "Add a content subdirectory")
    return replace(kb, content=content)


def make_linked_worktree_kb(kb: Kb, name: str = "linked-worktree") -> Kb:
    """Check out the repository in a linked worktree and keep its content subdirectory."""
    repository = Path(run_git(kb.content, "rev-parse", "--show-toplevel").strip())
    content_relative = kb.content.relative_to(repository)
    worktree = kb.home / name
    run_git(repository, "worktree", "add", "--quiet", "-b", name, str(worktree))
    return replace(kb, content=worktree / content_relative)


def make_remote_git_kb(root: Path) -> Kb:
    """A git content repository with a temporary bare origin and main tracking branch."""
    kb = make_git_kb(root)
    origin = root / "origin.git"
    run_git(root, "init", "--bare", "-q", "-b", "main", str(origin))
    run_git(kb.content, "remote", "add", "origin", str(origin))
    run_git(kb.content, "push", "-q", "--set-upstream", "origin", "main")
    return Kb(home=kb.home, content=kb.content, origin=origin)
