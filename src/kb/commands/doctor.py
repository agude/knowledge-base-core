"""kb doctor: name what is wrong with this machine's kb setup, and the fix for each problem.

Doctor is read only. It takes no lock, sets GIT_OPTIONAL_LOCKS=0 for every Git call, never
fetches, and writes no file. Each check gathers its own facts, so a check that cannot gather
them reports a warning or failure with the reason, and the remaining checks still run. The
rules that judge the facts live in kb.diagnosis.
"""

import json
import os
import platform as python_platform
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from kb import (
    __version__,
    args,
    config,
    corpus,
    dates,
    diagnosis,
    git,
    git_status,
    machine,
    setup_rules,
    skills,
    sync_state,
    token_cache,
    transcript_cache,
)
from kb.args import Spec
from kb.commands import curate, sync
from kb.commands.setup import existing_hook
from kb.diagnosis import Check, State
from kb.errors import KbError
from kb.platform import (
    antigravity_home,
    claude_home,
    codex_home,
    config_file,
    scheduler_commands,
    transcript_roots,
)

SPEC = Spec(
    usage="doctor",
    summary="Check this machine's kb setup and name the fix for each problem. Reads only.",
)
TIMEOUT_SECONDS = 30
SCRIPT_COMMAND = re.compile(r"exec '(.+)' hook pre-commit \"\$@\"")


@dataclass(frozen=True)
class Context:
    """What the checks read: the environment, the config file, the home, the platform, the clock."""

    environ: Mapping[str, str]
    configuration: Path
    home: Path
    platform: str
    now: datetime


def run(words: Sequence[str]) -> int:
    """Print one line per check, and return 1 when any check fails."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if parsed.words or parsed.values or parsed.switches:
        raise SPEC.usage_error()
    environ = os.environ
    home = Path.home()
    context = Context(
        environ=environ,
        configuration=config_file(environ, sys.platform, home),
        home=home,
        platform=sys.platform,
        now=dates.now(environ),
    )
    checks = gather(context)
    for check in checks:
        sys.stdout.write(f"{check.state.upper()} {check.name}: {check.message}\n")
        if check.state != "pass" and check.fix is not None:
            sys.stdout.write(f"  fix: {check.fix}\n")
    return 1 if any(check.state == "fail" for check in checks) else 0


def gather(context: Context) -> list[Check]:
    """Every check, in the order of the plan's table. A check that fails to gather is reported."""
    config_result, root = _config(context)

    def with_root(name: str, state: State, action: Callable[[Path], Check]) -> Check:
        if root is None:
            return Check(name, state, "no content root; see the config check", diagnosis.CONFIG_FIX)
        return _guarded(name, state, lambda: action(root))

    return [
        diagnosis.version_check(__version__, python_platform.python_version()),
        config_result,
        with_root("content", "fail", _content),
        with_root("gitattributes", "warn", _gitattributes),
        with_root("hook", "fail", _hook),
        with_root(
            "curation",
            "warn",
            lambda found: diagnosis.curation_check(curate.doctor_findings(found)),
        ),
        with_root("sync", "warn", lambda found: _sync(found, context)),
        with_root("cache", "warn", _cache),
        _guarded("scheduler", "warn", lambda: _scheduler(context)),
        _guarded("capture", "warn", lambda: _capture(context, root)),
        _guarded("instructions", "warn", lambda: _instructions(context, root)),
        _guarded("skills", "warn", lambda: _skills(context)),
        _guarded("allow-rules", "warn", lambda: _allow_rules(context)),
    ]


def _guarded(name: str, state: State, action: Callable[[], Check]) -> Check:
    """The check's result, or a state and the reason when its facts cannot be gathered."""
    try:
        return action()
    except (KbError, OSError, UnicodeError, subprocess.SubprocessError) as error:
        return Check(
            name, state, f"cannot check: {error}", "fix the cause, then run kb doctor again"
        )


def _config(context: Context) -> tuple[Check, Path | None]:
    """The content root and where its setting comes from."""
    source = "KB_CONTENT" if context.environ.get("KB_CONTENT") else str(context.configuration)
    try:
        root = config.content_root(context.environ, context.configuration)
    except KbError as error:
        return diagnosis.config_check(source, None, str(error)), None
    return diagnosis.config_check(source, str(root), None), root


def _content(root: Path) -> Check:
    """The Git state of the content root: repository, branch, origin, worktree, and origin."""
    top = git.run(root, "rev-parse", "--show-toplevel", optional_locks=False)
    repo = top.returncode == 0 and Path(top.stdout.strip()).resolve() == root.resolve()
    if not repo:
        return diagnosis.content_check(False, None, False, 0, False, None, None)
    branch_result = git.run(
        root, "symbolic-ref", "--quiet", "--short", "HEAD", optional_locks=False
    )
    branch = branch_result.stdout.strip() if branch_result.returncode == 0 else None
    origin = git.run(root, "remote", "get-url", "origin", optional_locks=False).returncode == 0
    dirty = _dirty_count(root)
    fetched, ahead, behind = False, None, None
    if branch is not None:
        remote_ref = f"refs/remotes/origin/{branch}"
        if (
            git.run(
                root, "show-ref", "--verify", "--quiet", remote_ref, optional_locks=False
            ).returncode
            == 0
        ):
            counts = git.run(
                root,
                "rev-list",
                "--left-right",
                "--count",
                f"HEAD...{remote_ref}",
                optional_locks=False,
            )
            values = counts.stdout.split()
            if counts.returncode == 0 and len(values) == 2 and all(v.isdigit() for v in values):
                fetched = True
                ahead, behind = int(values[0]), int(values[1])
    return diagnosis.content_check(True, branch, origin, dirty, fetched, ahead, behind)


def _dirty_count(root: Path) -> int:
    """The changed or untracked paths in the worktree."""
    result = git.run(
        root, "status", "--porcelain=v1", "-z", "--untracked-files=all", optional_locks=False
    )
    if result.returncode != 0:
        raise KbError(f"cannot inspect working tree: {result.stderr.rstrip()}")
    return len(git_status.parse_porcelain(result.stdout))


def _gitattributes(root: Path) -> Check:
    """The text and eol attributes that Git resolves for a path in the content root."""
    result = git.run(root, "check-attr", "text", "eol", "--", "probe.md", optional_locks=False)
    if result.returncode != 0:
        raise KbError(f"cannot read attributes: {result.stderr.rstrip()}")
    values: dict[str, str] = {}
    for line in result.stdout.splitlines():
        parts = line.split(": ", 2)
        if len(parts) == 3:
            values[parts[1]] = parts[2]
    return diagnosis.gitattributes_check(
        values.get("text", "unspecified"), values.get("eol", "unspecified")
    )


def _hook(root: Path) -> Check:
    """The pre-commit hook at Git's hooks path: its kind, whether it is kb's, and its kb."""
    result = git.run(
        root, "rev-parse", "--path-format=absolute", "--git-path", "hooks", optional_locks=False
    )
    if result.returncode != 0:
        raise KbError(f"cannot locate the hooks directory: {result.stderr.rstrip()}")
    hook = Path(result.stdout.strip()) / "pre-commit"
    found = existing_hook(hook)
    managed = found.kind == "file" and setup_rules.is_managed(found.data)
    problem = _kb_problem(found.data) if managed else None
    return diagnosis.hook_check(found.kind, managed, problem)


def _kb_problem(script: bytes) -> str | None:
    """Whether the kb that a managed hook names exists and prints a kb version, or the problem."""
    lines = script.decode("utf-8", errors="replace").splitlines()
    match = SCRIPT_COMMAND.fullmatch(lines[2]) if len(lines) > 2 else None
    if match is None:
        return "managed hook names no kb path"
    path = Path(match.group(1))
    if not path.exists():
        return f"kb path is missing: {path}"
    try:
        result = subprocess.run(
            [str(path), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return f"kb path does not run: {path}"
    if result.returncode != 0 or not setup_rules.version_line_ok(result.stdout):
        return f"kb path does not print a kb version: {path}"
    return None


def _sync(root: Path, context: Context) -> Check:
    """The sync outcome record in the common Git directory."""
    common = git.run(
        root, "rev-parse", "--path-format=absolute", "--git-common-dir", optional_locks=False
    )
    if common.returncode != 0:
        raise KbError(f"cannot locate the Git directory: {common.stderr.rstrip()}")
    try:
        state = sync_state.read(Path(common.stdout.strip()))
    except KbError as error:
        return diagnosis.sync_check(None, str(error), context.now)
    worktree = None
    if state is not None and state.last_outcome == "dirty":
        worktree = curate.worktree_changes(root)
    return diagnosis.sync_check(state, None, context.now, worktree)


def _cache(root: Path) -> Check:
    """The token cache: its path, size, and whether it matches the evidence files on disk."""
    check = diagnosis.cache_check(token_cache.status(root))
    legacy_paths = [
        root / "cache" / name for name in (token_cache.CACHE_FILE, transcript_cache.CACHE_FILE)
    ]
    removable = [str(path) for path in legacy_paths if path.is_file()]
    if removable:
        return replace(
            check, message=f"{check.message} (removable legacy files: {', '.join(removable)})"
        )
    return check


def _scheduler(context: Context) -> Check:
    """Gather the scheduler state and check the Ansible gate for a linked Linux timer."""
    commands = scheduler_commands(context.platform)
    if commands is None:
        return diagnosis.scheduler_check(context.platform, None, None)
    try:
        answers = tuple(_stdout(command) for command in commands)
    except (OSError, subprocess.SubprocessError) as error:
        return diagnosis.scheduler_check(context.platform, None, str(error))
    gate_present = (
        context.platform == "linux" and answers[0] == "linked" and _session_gate(context.home)
    )
    return diagnosis.scheduler_check(context.platform, answers, None, gate_present=gate_present)


def _session_gate(home: Path) -> bool:
    """Whether the Ansible startup timer and target are attached to the graphical session."""
    units = home / ".config" / "systemd" / "user"
    timer = units / "kb-sync-session.timer"
    target = units / "kb-sync-session.target"
    link = units / "graphical-session.target.wants" / timer.name
    return (
        timer.is_file()
        and target.is_file()
        and link.is_symlink()
        and link.is_file()
        and link.resolve() == timer.resolve()
    )


def _capture(context: Context, root: Path | None) -> Check:
    """Whether harvesting is enabled, the transcript roots are readable, and no transcript ages out."""
    harvest_since = config.read_harvest_since(context.configuration)
    claude_store = claude_home(context.environ, context.home)
    stores = transcript_roots(context.environ, context.platform, context.home)
    brains = (root / "brain" for root in stores.antigravity)
    roots = (stores.claude, stores.codex, stores.goose, *brains)
    unreadable = [
        str(path) for path in roots if path.exists() and not os.access(path, os.R_OK | os.X_OK)
    ]
    old_ready: int | None = None
    problem: str | None = None
    if harvest_since is not None:
        if root is None:
            problem = "no content root to read HEAD from"
        else:
            try:
                found = sync.backlog(
                    root,
                    context.environ,
                    machine.current_host(),
                    context.now,
                    harvest_since,
                    former_hosts=config.read_former_hosts(context.configuration),
                )
            except KbError as error:
                problem = str(error)
            else:
                cutoff = context.now - diagnosis.TRANSCRIPT_MAX_AGE
                old_ready = sum(
                    1 for modified in found.selection.ready_modified if modified < cutoff
                )
    return diagnosis.capture_check(
        harvest_since is not None,
        unreadable,
        old_ready,
        _claude_retention(claude_store),
        "unknown",
        problem,
    )


def _claude_retention(store: Path) -> str:
    """How long Claude Code keeps transcripts: its cleanupPeriodDays setting, or the default."""
    days = _json_object(store / "settings.json").get("cleanupPeriodDays")
    if type(days) is int:
        return f"for {days} days (cleanupPeriodDays)"
    return "for 30 days (default)"


def _instructions(context: Context, root: Path | None) -> Check:
    """Whether each host's global file has the canonical block, policy line optional."""
    if root is None:
        raise KbError("no content root, so the canonical block cannot be rendered")
    canonical = setup_rules.instruction_block(str(root))
    without_policy = setup_rules.instruction_block_without_policy()
    claude_file = claude_home(context.environ, context.home) / "CLAUDE.md"
    codex_file = codex_home(context.environ, context.home) / "AGENTS.md"
    problems = {
        "claude": diagnosis.instruction_problem(_read_text(claude_file), canonical, without_policy),
        "codex": diagnosis.instruction_problem(_read_text(codex_file), canonical, without_policy),
    }
    antigravity = antigravity_home(context.environ, context.home)
    if antigravity is not None:
        # The dotfiles link one instruction file for every host, so the Claude Code form passes.
        problems["antigravity"] = diagnosis.instruction_problem(
            _read_text(antigravity / "AGENTS.md"),
            setup_rules.antigravity_block(str(root)),
            canonical,
            without_policy,
        )
        problems["antigravity rule"] = diagnosis.antigravity_rule_problem(
            _read_text(antigravity / "config" / "rules" / "kb.md")
        )
    return diagnosis.instructions_check(problems)


def _skills(context: Context) -> Check:
    """Whether Claude Code and Codex have both packaged skills installed and unchanged."""
    claude_store = claude_home(context.environ, context.home)
    hosts = (
        ("Claude Code", claude_store / "skills"),
        ("Codex", context.home / ".agents" / "skills"),
    )
    findings = []
    foreign = False
    descriptions = {
        skills.SkillAction.INSTALL: "is missing",
        skills.SkillAction.UPDATE: "differs from the package",
        skills.SkillAction.REFUSE_FOREIGN: "is unmanaged",
        skills.SkillAction.UNCHANGED: "is unchanged",
    }
    for host, directory in hosts:
        for name in skills.SKILL_NAMES:
            action = skills.classify(directory / name, skills.package_files(name))
            if action is skills.SkillAction.UNCHANGED:
                continue
            findings.append(f"{host} {name} {descriptions[action]}")
            foreign = foreign or action is skills.SkillAction.REFUSE_FOREIGN
    return diagnosis.skills_check(tuple(findings), foreign)


def _allow_rules(context: Context) -> Check:
    """Whether each host approves every working-agent command and no broader kb command."""
    claude_store = claude_home(context.environ, context.home)
    codex_store = codex_home(context.environ, context.home)
    problems: dict[str, Sequence[str]] = {
        "claude": diagnosis.claude_allow_problems(
            _claude_allow(claude_store / "settings.json"), context.platform
        ),
        "codex": diagnosis.codex_allow_problems(*_codex_rules(codex_store / "rules")),
    }
    antigravity = antigravity_home(context.environ, context.home)
    if antigravity is not None:
        problems["antigravity"] = diagnosis.antigravity_allow_problems(
            _antigravity_allow(antigravity / "config" / "config.json")
        )
    return diagnosis.allow_rules_check(problems)


def _claude_allow(settings: Path) -> list[str] | None:
    """The permissions.allow list of a Claude Code settings file, or None when it has none."""
    data = _json_object(settings)
    permissions = data.get("permissions")
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    if not isinstance(allow, list):
        return None
    return [rule for rule in allow if isinstance(rule, str)]


def _antigravity_allow(configuration: Path) -> list[str]:
    """The permissions granted in the Antigravity app, or none when the file has no such list.

    Google does not document this file. Antigravity 2.43.1 stores the grants from Settings >
    Permissions under userSettings.globalPermissionGrants.allow.
    """
    value: object = _json_object(configuration)
    for key in ("userSettings", "globalPermissionGrants", "allow"):
        value = value.get(key) if isinstance(value, dict) else None
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _codex_rules(directory: Path) -> tuple[str | None, tuple[str, ...]]:
    """The text of the rules files Codex loads from a directory, and the symlinked ones it skips.

    Codex 0.165.0 loads only regular `*.rules` files and does not follow symbolic links. The
    text is None when no regular rules file exists.
    """
    if not directory.is_dir():
        return None, ()
    candidates = sorted(directory.glob("*.rules"))
    linked = tuple(path.name for path in candidates if path.is_symlink())
    loaded = [path for path in candidates if path.is_file() and not path.is_symlink()]
    if not loaded:
        return None, linked
    return "\n".join(_read_text(path) or "" for path in loaded), linked


def _json_object(path: Path) -> dict[str, object]:
    """A JSON object from a file, or an empty object when the file is absent."""
    if not path.is_file():
        return {}
    try:
        data = json.loads(corpus.strip_bom(setup_rules.read_agent_text(path)))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise KbError(f"cannot read {path}: {error}") from error
    return data if isinstance(data, dict) else {}


def _read_text(path: Path) -> str | None:
    """Read host files using the same encoding constraints as the host."""
    if not path.is_file():
        return None
    text = setup_rules.read_agent_text(path)
    if path.suffix == ".rules" and text.startswith(corpus.BOM):
        raise KbError(f"Codex rejects the UTF-8 BOM in {path}. Save it as UTF-8 without a BOM.")
    return corpus.strip_bom(text).replace("\r\n", "\n").replace("\r", "\n")


def _stdout(command: Sequence[str]) -> str:
    """The stripped standard output of a command. Its exit status is not an error here."""
    result = subprocess.run(
        list(command),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=TIMEOUT_SECONDS,
    )
    return result.stdout.strip()
