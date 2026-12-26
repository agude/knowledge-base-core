"""Pure checks for `kb doctor`. Each takes facts that were already gathered, and returns a Check.

Nothing here reads the file system, runs Git, or reads the clock except through its arguments.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from kb import setup_rules, token_cache
from kb.platform import LAUNCH_AGENT, LINUX, MACOS, WINDOWS
from kb.sync_state import SyncState

State = Literal["pass", "warn", "fail"]
SYNC_MAX_AGE = timedelta(minutes=60)
# How long an open curation batch may hold sync back before doctor reports a failure.
DIRTY_MAX_AGE = timedelta(hours=4)
MAX_LISTED_PATHS = 5
TRANSCRIPT_MAX_AGE = timedelta(days=20)
TIMER = "kb-sync.timer"
TASK = "kb-sync"
# launchctl list prints the last exit as a wait status: the exit code times 256, or a signal.
LAST_EXIT_STATUS = re.compile(r'^\s*"LastExitStatus" = (-?\d+);$', re.MULTILINE)
# Task Scheduler states in which the task will run on its triggers.
TASK_ENABLED = frozenset(("Ready", "Running", "Queued"))
WORKING = setup_rules.WORKING_COMMANDS
EXPECTED_CODEX = frozenset(("kb", *command.split()) for command in WORKING)
PATTERN = re.compile(r"pattern\s*=\s*\[([^\]]*)\]")
DECISION = re.compile(r'decision\s*=\s*"(\w+)"')
QUOTED = re.compile(r'"([^"]*)"')
ANTIGRAVITY_KB = re.compile(r"command\((?:regex:)?kb(?![\w-]).*\)")
ANTIGRAVITY_WORKING = re.compile(
    rf"command\((?:regex:)?kb (?:{'|'.join(map(re.escape, WORKING))})(?![\w-]).*\)"
)
CONFIG_FIX = "set content to an existing content repository, with kb setup --content PATH"


@dataclass(frozen=True)
class Check:
    """One line of doctor output: a check's name, its state, its message, and its fix."""

    name: str
    state: State
    message: str
    fix: str | None = None


def version_check(kb_version: str, python_version: str) -> Check:
    """The installed kb version and the Python version that runs it."""
    return Check("version", "pass", f"kb {kb_version}, Python {python_version}")


def config_check(source: str, root: str | None, problem: str | None) -> Check:
    """Whether the content root resolves, and where its setting comes from."""
    if problem is None and root is not None:
        return Check("config", "pass", f"content root {root} (from {source})")
    return Check("config", "fail", problem or "no content root", CONFIG_FIX)


def content_check(
    repo: bool,
    branch: str | None,
    origin: bool,
    dirty: int,
    fetched: bool,
    ahead: int | None,
    behind: int | None,
) -> Check:
    """Whether the content root is a clean Git repository on a branch, level with origin."""
    fails: list[str] = []
    if not repo:
        return Check(
            "content",
            "fail",
            "not a Git repository",
            "make the content root a Git repository; kb setup --init creates one",
        )
    if branch is None:
        fails.append("detached HEAD")
    if not origin:
        fails.append("no origin remote")
    if fails:
        return Check("content", "fail", "; ".join(fails), "check out a branch and add origin")
    warnings: list[str] = []
    if dirty:
        warnings.append(f"{dirty} changed path(s) in the worktree")
    if not fetched:
        warnings.append(f"origin/{branch} has not been fetched")
    if ahead:
        warnings.append(f"{ahead} unpublished commit(s)")
    if behind:
        warnings.append(f"{behind} commit(s) not yet pulled from origin")
    if warnings:
        return Check("content", "warn", "; ".join(warnings), "run kb sync")
    return Check("content", "pass", f"branch {branch}, clean, level with origin/{branch}")


def gitattributes_check(text: str, eol: str) -> Check:
    """Whether `* text=auto eol=lf` is in effect for the content root."""
    if text == "auto" and eol == "lf":
        return Check("gitattributes", "pass", "* text=auto eol=lf is in effect")
    return Check(
        "gitattributes",
        "warn",
        f"text={text}, eol={eol}",
        "add the line `* text=auto eol=lf` to .gitattributes in the content root",
    )


def hook_check(kind: str, managed: bool, kb_problem: str | None) -> Check:
    """Whether the pre-commit hook is kb's, and whether the kb it names runs."""
    if kind == "absent":
        return Check("hook", "fail", "absent", "run kb setup")
    if kind in {"link", "other"} or (kind == "file" and not managed):
        return Check(
            "hook",
            "fail",
            "not installed by kb",
            "move it aside, then run kb setup",
        )
    if kb_problem is not None:
        return Check("hook", "fail", kb_problem, "run kb setup --kb PATH")
    return Check("hook", "pass", "installed by kb setup; its kb runs --version")


def curation_check(findings: Sequence[str]) -> Check:
    """Whether any curation batch is unsettled or committed but not published."""
    if not findings:
        return Check("curation", "pass", "no unsettled batch")
    return Check("curation", "warn", "; ".join(findings), "run the status command named above")


def sync_check(
    state: SyncState | None,
    problem: str | None,
    now: datetime,
    worktree: tuple[Sequence[str], Sequence[str]] | None = None,
) -> Check:
    """Whether the last regular sync exchanged with origin within the last hour.

    worktree holds the changed paths and the stray ones among them, those that no open
    curation batch would publish. It explains a run that ended dirty.
    """
    if problem is not None:
        return Check("sync", "fail", f"record unreadable: {problem}", "run kb sync")
    if state is None:
        return Check("sync", "fail", "No record", "run kb sync")
    if state.last_outcome == "dirty" and worktree is not None:
        return _dirty_check(state, now, *worktree)
    if state.last_outcome != "ok":
        detail = f": {state.message}" if state.message else ""
        return Check("sync", "warn", f"last run ended {state.last_outcome}{detail}", "run kb sync")
    if state.message:
        return Check(
            "sync", "warn", f"last run ended ok with a warning: {state.message}", "run kb sync"
        )
    if state.last_exchange is None:
        return Check("sync", "warn", "no successful exchange recorded", "run kb sync")
    if now - state.last_exchange > SYNC_MAX_AGE:
        return Check(
            "sync",
            "warn",
            f"last exchange {_stamp(state.last_exchange)}, older than 60 minutes",
            "run kb sync; then check the scheduler",
        )
    return Check("sync", "pass", f"last exchange {_stamp(state.last_exchange)}")


def _dirty_check(
    state: SyncState, now: datetime, changed: Sequence[str], stray: Sequence[str]
) -> Check:
    """Why sync stopped before pulling and pushing, and since when."""
    if not changed:
        return Check(
            "sync", "warn", "last run ended dirty; the worktree is clean now", "run kb sync"
        )
    if state.last_exchange is None:
        since = "no exchange with origin recorded"
        age = None
    else:
        age = now - state.last_exchange
        since = f"no exchange with origin since {_stamp(state.last_exchange)} ({_age(age)})"
    if stray:
        return Check(
            "sync",
            "fail",
            f"{since}; changed outside any curation batch: {_paths(stray)}",
            "commit or discard these changes in the content root; "
            "to correct an observation, record a new one",
        )
    if age is None or age > DIRTY_MAX_AGE:
        return Check(
            "sync",
            "fail",
            f"{since}; an open curation batch holds {len(changed)} changed path(s)",
            "settle and finish the batch named by the curation check",
        )
    return Check(
        "sync",
        "warn",
        f"{since}; an open curation batch holds {len(changed)} changed path(s)",
        "finish the batch; sync resumes after kb curate finish",
    )


def _paths(paths: Sequence[str]) -> str:
    """The first paths, comma separated, with a count of the rest."""
    shown = ", ".join(paths[:MAX_LISTED_PATHS])
    rest = len(paths) - MAX_LISTED_PATHS
    return f"{shown}, and {rest} more" if rest > 0 else shown


def _age(age: timedelta) -> str:
    """A duration in whole hours, or minutes below one hour."""
    minutes = max(0, int(age.total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} minutes ago"
    return f"{minutes // 60} hours ago"


def cache_check(cache: token_cache.CacheStatus) -> Check:
    """Where the token cache is, its size, and whether it matches the evidence files on disk."""
    if cache.state == "none":
        return Check(
            "cache",
            "pass",
            "not used: caching requires a standalone Git worktree and an external cache directory",
        )
    if cache.state == "missing":
        return Check("cache", "warn", f"missing: {cache.path}", "run kb sync")
    if cache.state == "stale":
        return Check(
            "cache",
            "warn",
            f"stale: {cache.path}, {cache.entries} entries, {cache.size} bytes",
            "run kb sync",
        )
    return Check(
        "cache", "pass", f"{cache.path}: {cache.entries} entries, {cache.size} bytes, current"
    )


def scheduler_check(
    platform: str,
    answers: Sequence[str] | None,
    problem: str | None,
    *,
    gate_present: bool = False,
) -> Check:
    """Judge the timer and session gate on Linux, the LaunchAgent on macOS, or the Windows task."""
    if platform == WINDOWS:
        return _task_check(answers, problem)
    if platform == MACOS:
        return _launch_agent_check(answers, problem)
    if platform != LINUX:
        return Check(
            "scheduler", "warn", f"not checked on {platform}", "check the scheduler by hand"
        )
    if problem is not None or answers is None:
        return Check(
            "scheduler", "warn", f"cannot query systemctl: {problem}", "check the timer by hand"
        )
    unit_state, active_state = answers
    message = f"{TIMER} is {unit_state or 'unknown'} and {active_state or 'unknown'}"
    if unit_state == "linked":
        if not gate_present:
            return Check(
                "scheduler",
                "warn",
                f"{message}, but the graphical session gate is missing or incomplete",
                "reapply the Ansible knowledge_base role to restore the graphical session gate",
            )
        if active_state == "active":
            return Check("scheduler", "pass", f"{message} through the graphical session gate")
        fix = "check graphical-session.target and kb-sync-session.timer for this user"
    elif unit_state == "enabled" and active_state == "active":
        return Check("scheduler", "pass", message)
    elif unit_state == "disabled" and active_state in {"active", "inactive"}:
        action = "enable" if active_state == "active" else "enable and start"
        fix = f"{action} {TIMER} for this user"
    elif unit_state == "enabled" and active_state == "inactive":
        fix = f"start {TIMER} for this user"
    else:
        fix = f"inspect the timer with systemctl --user status {TIMER}"
    return Check("scheduler", "warn", message, fix)


def _launch_agent_check(answers: Sequence[str] | None, problem: str | None) -> Check:
    """Whether the macOS kb-sync LaunchAgent is loaded and its last run succeeded."""
    if problem is not None or answers is None:
        return Check(
            "scheduler",
            "warn",
            f"cannot query launchctl: {problem}",
            f"check the {LAUNCH_AGENT} agent by hand",
        )
    (listing,) = answers
    if not listing:
        return Check(
            "scheduler",
            "warn",
            f"{LAUNCH_AGENT} is not loaded",
            f"load it: launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{LAUNCH_AGENT}.plist",
        )
    found = LAST_EXIT_STATUS.search(listing)
    if found is None:
        return Check("scheduler", "pass", f"{LAUNCH_AGENT} is loaded and has not run yet")
    status = int(found.group(1))
    if status == 0:
        return Check("scheduler", "pass", f"{LAUNCH_AGENT} is loaded and its last run exited 0")
    signal = -status if status < 0 else status & 0x7F
    outcome = f"was stopped by signal {signal}" if signal else f"exited {status >> 8}"
    return Check(
        "scheduler",
        "warn",
        f"{LAUNCH_AGENT} is loaded, but its last run {outcome}",
        "run kb sync to see the failure",
    )


def _task_check(answers: Sequence[str] | None, problem: str | None) -> Check:
    """Whether the Windows kb-sync task is registered and enabled."""
    if problem is not None or answers is None:
        return Check(
            "scheduler",
            "warn",
            f"cannot query Task Scheduler: {problem}",
            "check the kb-sync task by hand",
        )
    (state,) = answers
    if state in TASK_ENABLED:
        return Check("scheduler", "pass", f"{TASK} task is {state.lower()}")
    if not state:
        return Check(
            "scheduler",
            "warn",
            f"{TASK} task is not registered",
            "run contrib/windows/register-kb-sync.ps1",
        )
    return Check(
        "scheduler",
        "warn",
        f"{TASK} task is {state.lower()}",
        f"enable it: Enable-ScheduledTask -TaskName {TASK}",
    )


def capture_check(
    harvest_set: bool,
    unreadable: Sequence[str],
    old_ready: int | None,
    claude_retention: str,
    codex_retention: str,
    problem: str | None,
) -> Check:
    """Whether capture is enabled, its roots are readable, and no ready transcript is ageing out."""
    if problem is not None:
        return Check("capture", "warn", f"cannot check capture: {problem}", "run kb doctor again")
    if not harvest_set:
        return Check(
            "capture",
            "warn",
            "Capture disabled (harvest_since unset)",
            "run kb setup --enable-capture",
        )
    if unreadable:
        return Check(
            "capture",
            "warn",
            "unreadable transcript root: " + ", ".join(unreadable),
            "make the transcript root readable by this user",
        )
    if old_ready:
        return Check(
            "capture",
            "warn",
            f"{old_ready} ready transcript(s) older than 20 days; Claude Code keeps transcripts "
            f"{claude_retention}; Codex retention is {codex_retention}",
            "run kb sync now, so the transcripts are harvested before the host deletes them",
        )
    return Check(
        "capture",
        "pass",
        "harvest_since set; transcript roots readable; no ready transcript older than 20 days",
    )


def instructions_check(problems: dict[str, str | None]) -> Check:
    """Whether each host's global file contains the canonical instruction block."""
    failed = [f"{host}: {problem}" for host, problem in problems.items() if problem is not None]
    if failed:
        return Check(
            "instructions",
            "warn",
            "; ".join(failed),
            "run kb setup --agents or update managed dotfiles with kb setup --print instructions "
            "or antigravity-rule",
        )
    return Check("instructions", "pass", "each host's global file has the canonical block")


def skills_check(findings: Sequence[str], foreign: bool = False) -> Check:
    """Whether each host has the packaged skills and the setup command that fixes the findings."""
    if not findings:
        return Check("skills", "pass", "both skills match the package for Claude Code and Codex")
    fix = "move unmanaged skill paths aside, then run kb setup" if foreign else "run kb setup"
    return Check("skills", "warn", "; ".join(findings), fix)


def allow_rules_check(problems: dict[str, Sequence[str]]) -> Check:
    """Whether each host has every rule for its available tools and no broader kb rule."""
    failed = {host: "; ".join(items) for host, items in problems.items() if items}
    if failed:
        fixes = []
        if failed.keys() - {"antigravity"}:
            fixes.append(
                "run kb setup --agents or update managed dotfiles with "
                "kb setup --print allow-claude or allow-codex"
            )
        if "antigravity" in failed:
            fixes.append(
                "in Antigravity, open Settings > Permissions and replace each broader kb "
                "permission with the lines from kb setup --print allow-antigravity"
            )
        message = " | ".join(f"{host}: {items}" for host, items in failed.items())
        return Check("allow-rules", "warn", message, "; ".join(fixes))
    message = (
        "Claude Code and Codex have every working-agent rule for their available shell tools, "
        "and no host has a broader kb rule"
    )
    return Check("allow-rules", "pass", message)


def instruction_problem(text: str | None, *accepted: str) -> str | None:
    """What is wrong with a host's global file, or None when its block is an accepted form."""
    if text is None:
        return "no global file"
    lines = text.splitlines()
    begin, end = setup_rules.BEGIN_MARKER, setup_rules.END_MARKER
    if begin not in lines:
        return "no kb block"
    start = lines.index(begin)
    if end not in lines[start + 1 :]:
        return "kb block has no end marker"
    stop = lines.index(end, start)
    block = "\n".join(lines[start : stop + 1]) + "\n"
    if block in accepted:
        return None
    return "block differs from the canonical block"


def antigravity_rule_problem(text: str | None) -> str | None:
    """What is wrong with Antigravity's kb rule file, or None when it matches the package."""
    if text is None:
        return "no rules/kb.md, so kb fails in the terminal sandbox"
    if text.splitlines() != setup_rules.antigravity_rule().splitlines():
        return "rules/kb.md differs from the package"
    return None


def claude_allow_problems(rules: Sequence[str] | None, platform: str) -> tuple[str, ...]:
    """Missing working-agent rules and broader kb rules for this platform's Claude tools."""
    if rules is None:
        return ("no permissions.allow list",)
    normalized = {claude_form(rule) for rule in rules}
    expected = frozenset(setup_rules.claude_rules(platform))
    shell_prefixes = tuple(f"{tool}(kb" for tool in setup_rules.claude_shell_tools(platform))
    problems = [f"missing {rule}" for rule in sorted(expected - normalized)]
    problems.extend(
        f"broader {rule}"
        for rule in sorted(normalized)
        if rule.startswith(shell_prefixes) and rule not in expected
    )
    return tuple(problems)


def codex_allow_problems(text: str | None, linked: Sequence[str] = ()) -> tuple[str, ...]:
    """Missing working-agent prefix rules and broader kb allow rules in Codex rules files.

    text holds the regular rules files that Codex loads. linked names the symlinked rules
    files, which Codex skips.
    """
    skipped = tuple(f"{name} is a symbolic link, which Codex skips" for name in linked)
    if text is None:
        return (*skipped, "no rules files")
    allowed: set[tuple[str, ...]] = set()
    for chunk in text.split("prefix_rule(")[1:]:
        pattern = PATTERN.search(chunk)
        if pattern is None:
            continue
        decision = DECISION.search(chunk)
        if (decision.group(1) if decision else "allow") == "allow":
            allowed.add(tuple(QUOTED.findall(pattern.group(1))))
    problems = [*skipped]
    problems.extend(
        f"missing kb {command}" for command in WORKING if ("kb", *command.split()) not in allowed
    )
    problems.extend(
        f"broader {' '.join(tokens)}"
        for tokens in sorted(allowed)
        if tokens[:1] == ("kb",) and tokens not in EXPECTED_CODEX
    )
    return tuple(problems)


def antigravity_allow_problems(permissions: Sequence[str]) -> tuple[str, ...]:
    """Antigravity permissions that approve more than the working kb commands.

    A missing permission is not a problem. Antigravity then asks before it runs the command,
    and setup cannot add the permission because the app owns the file that stores it.
    """
    return tuple(
        f"broader {permission}"
        for permission in sorted(set(permissions))
        if ANTIGRAVITY_KB.fullmatch(permission) and not ANTIGRAVITY_WORKING.fullmatch(permission)
    )


def claude_form(rule: str) -> str:
    """The space form of a Claude Code Bash rule. The colon form is equivalent at the end."""
    return rule[:-3] + " *)" if rule.endswith(":*)") else rule


def _stamp(moment: datetime) -> str:
    """A UTC timestamp in the form the sync record uses."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
