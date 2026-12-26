"""The pure doctor checks: each state of each check, and the rules that judge the host files."""

import sys
from datetime import UTC, datetime, timedelta

import pytest

from kb import diagnosis, setup_rules
from kb.diagnosis import Check
from kb.sync_state import SyncState

NOW = datetime(2026, 10, 26, 12, tzinfo=UTC)
CANONICAL = setup_rules.instruction_block("/data/content")
CLAUDE_RULES = [
    f"{tool}(kb {word} *)"
    for tool in setup_rules.claude_shell_tools(sys.platform)
    for word in setup_rules.WORKING_COMMANDS
]


def record(
    outcome: str = "ok", exchange: datetime | None = NOW, message: str | None = None
) -> SyncState:
    return SyncState("0.1.0", NOW, outcome, exchange, message)


def test_the_version_check_always_passes() -> None:
    assert diagnosis.version_check("0.1.0", "3.15.0") == Check(
        "version", "pass", "kb 0.1.0, Python 3.15.0"
    )


def test_the_config_check_names_its_source_or_fails_with_the_problem() -> None:
    passed = diagnosis.config_check("KB_CONTENT", "/data/content", None)
    failed = diagnosis.config_check("config.toml", None, "no content setting")

    assert passed.state == "pass"
    assert passed.message == "content root /data/content (from KB_CONTENT)"
    assert (failed.state, failed.message) == ("fail", "no content setting")
    assert failed.fix == diagnosis.CONFIG_FIX
    assert diagnosis.config_check("x", None, None).message == "no content root"


@pytest.mark.parametrize(
    ("args", "state", "message"),
    [
        ((False, None, False, 0, False, None, None), "fail", "not a Git repository"),
        ((True, None, True, 0, False, None, None), "fail", "detached HEAD"),
        ((True, "main", False, 0, False, None, None), "fail", "no origin remote"),
        ((True, "main", True, 0, True, 0, 0), "pass", "branch main, clean, level with origin/main"),
        ((True, "main", True, 2, True, 0, 0), "warn", "2 changed path(s) in the worktree"),
        ((True, "main", True, 0, False, None, None), "warn", "origin/main has not been fetched"),
        ((True, "main", True, 0, True, 3, 0), "warn", "3 unpublished commit(s)"),
        ((True, "main", True, 0, True, 0, 4), "warn", "4 commit(s) not yet pulled from origin"),
    ],
)
def test_the_content_check_states(args: tuple[object, ...], state: str, message: str) -> None:
    check = diagnosis.content_check(*args)  # type: ignore[arg-type]

    assert check.state == state
    assert check.message.startswith(message)


def test_the_content_check_reports_every_problem_at_once() -> None:
    check = diagnosis.content_check(True, "main", True, 1, True, 2, 3)

    assert check.state == "warn"
    assert check.message == (
        "1 changed path(s) in the worktree; 2 unpublished commit(s); "
        "3 commit(s) not yet pulled from origin"
    )


def test_the_gitattributes_check_requires_text_auto_and_eol_lf() -> None:
    assert diagnosis.gitattributes_check("auto", "lf").state == "pass"
    missing = diagnosis.gitattributes_check("unspecified", "unspecified")

    assert missing.state == "warn"
    assert missing.message == "text=unspecified, eol=unspecified"
    assert missing.fix is not None and "text=auto eol=lf" in missing.fix


@pytest.mark.parametrize(
    ("kind", "managed", "problem", "state", "message"),
    [
        ("absent", False, None, "fail", "absent"),
        ("link", False, None, "fail", "not installed by kb"),
        ("other", False, None, "fail", "not installed by kb"),
        ("file", False, None, "fail", "not installed by kb"),
        ("file", True, "kb path is missing: /x", "fail", "kb path is missing: /x"),
        ("file", True, None, "pass", "installed by kb setup; its kb runs --version"),
    ],
)
def test_the_hook_check_states(
    kind: str, managed: bool, problem: str | None, state: str, message: str
) -> None:
    check = diagnosis.hook_check(kind, managed, problem)

    assert (check.state, check.message) == (state, message)


def test_the_curation_check_passes_without_findings_and_warns_with_them() -> None:
    assert diagnosis.curation_check(()) == Check("curation", "pass", "no unsettled batch")

    warned = diagnosis.curation_check(("batch B has unsettled work; run: kb curate status B",))

    assert warned.state == "warn"
    assert "kb curate status B" in warned.message


def test_the_sync_check_covers_every_record_state() -> None:
    assert diagnosis.sync_check(None, "bad json", NOW).message == "record unreadable: bad json"
    assert diagnosis.sync_check(None, None, NOW) == Check(
        "sync", "fail", "No record", "run kb sync"
    )
    dirty = diagnosis.sync_check(record("dirty", None, None), None, NOW)
    assert dirty.state == "warn"
    assert dirty.message == "last run ended dirty"
    failed = diagnosis.sync_check(record("error", NOW, "sync: push failed"), None, NOW)
    assert failed.message == "last run ended error: sync: push failed"
    never = diagnosis.sync_check(record("ok", None, None), None, NOW)
    assert (never.state, never.message) == ("warn", "no successful exchange recorded")
    stale = diagnosis.sync_check(record(), None, NOW + timedelta(minutes=61))
    assert stale.state == "warn"
    assert stale.message == "last exchange 2026-10-26T12:00:00Z, older than 60 minutes"
    fresh = diagnosis.sync_check(record(), None, NOW + timedelta(minutes=60))
    assert (fresh.state, fresh.message) == ("pass", "last exchange 2026-10-26T12:00:00Z")


def test_the_sync_check_warns_about_an_ok_run_with_a_warning() -> None:
    warning = "committed, but Git reported an error: reported failure"

    warned = diagnosis.sync_check(record("ok", NOW, warning), None, NOW)

    assert warned == Check(
        "sync", "warn", f"last run ended ok with a warning: {warning}", "run kb sync"
    )
    assert diagnosis.sync_check(record("ok", NOW, None), None, NOW).state == "pass"


def test_the_scheduler_reports_an_unsupported_platform_or_missing_systemctl() -> None:
    other = diagnosis.scheduler_check("freebsd14", None, None)
    assert (other.state, other.message) == ("warn", "not checked on freebsd14")
    missing = diagnosis.scheduler_check("linux", None, "no systemctl")
    assert (missing.state, missing.message) == ("warn", "cannot query systemctl: no systemctl")


def launchctl_listing(last_exit_status: int | None) -> str:
    """What launchctl list prints for a loaded agent, with or without a last exit."""
    status = "" if last_exit_status is None else f'\t"LastExitStatus" = {last_exit_status};\n'
    return f'{{\n\t"Label" = "com.agude.kb-sync";\n{status}\t"OnDemand" = true;\n}};'


@pytest.mark.parametrize(
    ("listing", "state", "message", "fix"),
    [
        (
            launchctl_listing(0),
            "pass",
            "com.agude.kb-sync is loaded and its last run exited 0",
            None,
        ),
        (launchctl_listing(None), "pass", "com.agude.kb-sync is loaded and has not run yet", None),
        (
            launchctl_listing(256),
            "warn",
            "com.agude.kb-sync is loaded, but its last run exited 1",
            "run kb sync to see the failure",
        ),
        (
            launchctl_listing(9),
            "warn",
            "com.agude.kb-sync is loaded, but its last run was stopped by signal 9",
            "run kb sync to see the failure",
        ),
        (
            launchctl_listing(-15),
            "warn",
            "com.agude.kb-sync is loaded, but its last run was stopped by signal 15",
            "run kb sync to see the failure",
        ),
        (
            "",
            "warn",
            "com.agude.kb-sync is not loaded",
            "load it: launchctl bootstrap gui/$(id -u) "
            "~/Library/LaunchAgents/com.agude.kb-sync.plist",
        ),
    ],
)
def test_the_macos_scheduler_reads_the_launch_agent_and_its_last_exit(
    listing: str, state: str, message: str, fix: str | None
) -> None:
    check = diagnosis.scheduler_check("darwin", (listing,), None)
    assert (check.state, check.message, check.fix) == (state, message, fix)


def test_a_missing_launchctl_is_a_scheduler_warning() -> None:
    check = diagnosis.scheduler_check("darwin", None, "no launchctl")
    assert (check.state, check.message) == ("warn", "cannot query launchctl: no launchctl")


@pytest.mark.parametrize(
    ("unit_state", "active_state", "gate_present", "state", "fix"),
    [
        ("enabled", "active", False, "pass", None),
        ("enabled", "inactive", False, "warn", "start kb-sync.timer for this user"),
        ("disabled", "active", False, "warn", "enable kb-sync.timer for this user"),
        ("disabled", "inactive", False, "warn", "enable and start kb-sync.timer for this user"),
        (
            "linked",
            "inactive",
            True,
            "warn",
            "check graphical-session.target and kb-sync-session.timer for this user",
        ),
        (
            "enabled",
            "failed",
            False,
            "warn",
            "inspect the timer with systemctl --user status kb-sync.timer",
        ),
    ],
)
def test_the_linux_scheduler_fix_matches_the_timer_state(
    unit_state: str, active_state: str, gate_present: bool, state: diagnosis.State, fix: str | None
) -> None:
    check = diagnosis.scheduler_check(
        "linux", (unit_state, active_state), None, gate_present=gate_present
    )

    assert check == Check(
        "scheduler", state, f"kb-sync.timer is {unit_state} and {active_state}", fix
    )


@pytest.mark.parametrize(
    ("answers", "problem", "state", "message", "fix"),
    [
        (("Ready",), None, "pass", "kb-sync task is ready", None),
        (("Running",), None, "pass", "kb-sync task is running", None),
        (
            ("",),
            None,
            "warn",
            "kb-sync task is not registered",
            "run contrib/windows/register-kb-sync.ps1",
        ),
        (
            ("Disabled",),
            None,
            "warn",
            "kb-sync task is disabled",
            "enable it: Enable-ScheduledTask -TaskName kb-sync",
        ),
        (
            None,
            "no powershell.exe",
            "warn",
            "cannot query Task Scheduler: no powershell.exe",
            "check the kb-sync task by hand",
        ),
    ],
)
def test_the_windows_scheduler_reads_the_kb_sync_task_state(
    answers: tuple[str, ...] | None, problem: str | None, state: str, message: str, fix: str | None
) -> None:
    check = diagnosis.scheduler_check("win32", answers, problem)
    assert (check.state, check.message, check.fix) == (state, message, fix)


def test_the_capture_check_covers_each_warning_and_the_pass() -> None:
    passed = diagnosis.capture_check(True, (), 0, "for 30 days (default)", "unknown", None)
    assert passed.state == "pass"
    disabled = diagnosis.capture_check(False, (), None, "for 30 days (default)", "unknown", None)
    assert disabled.message == "Capture disabled (harvest_since unset)"
    assert disabled.fix == "run kb setup --enable-capture"
    unreadable = diagnosis.capture_check(True, ("/x",), None, "d", "unknown", None)
    assert unreadable.message == "unreadable transcript root: /x"
    aging = diagnosis.capture_check(
        True, (), 2, "for 36500 days (cleanupPeriodDays)", "unknown", None
    )
    assert aging.state == "warn"
    assert aging.message.startswith("2 ready transcript(s) older than 20 days")
    assert "for 36500 days (cleanupPeriodDays)" in aging.message
    assert "Codex retention is unknown" in aging.message
    failed = diagnosis.capture_check(True, (), None, "d", "unknown", "no HEAD")
    assert failed.message == "cannot check capture: no HEAD"


def test_the_instructions_and_allow_checks_name_each_host() -> None:
    assert diagnosis.instructions_check({"claude": None, "codex": None}).state == "pass"
    bad = diagnosis.instructions_check({"claude": "no global file", "codex": None})
    assert (bad.state, bad.message) == ("warn", "claude: no global file")
    assert diagnosis.allow_rules_check({"claude": (), "codex": ()}).state == "pass"
    rules = diagnosis.allow_rules_check({"claude": ("missing x",), "codex": ()})
    assert (rules.state, rules.message) == ("warn", "claude: missing x")
    for check in (bad, rules):
        assert check.fix and "kb setup --agents" in check.fix and "kb setup --print" in check.fix


def test_the_skills_check_passes_or_names_the_setup_fix() -> None:
    passed = diagnosis.skills_check(())
    assert passed.state == "pass"
    assert passed.message == "both skills match the package for Claude Code and Codex"
    missing = diagnosis.skills_check(("Claude Code curate is missing",))
    assert (missing.state, missing.fix) == ("warn", "run kb setup")


def test_an_instruction_file_without_the_canonical_block_has_a_named_problem() -> None:
    assert diagnosis.instruction_problem(None, CANONICAL) == "no global file"
    assert diagnosis.instruction_problem("plain text\n", CANONICAL) == "no kb block"
    open_block = setup_rules.BEGIN_MARKER + "\nno end\n"
    assert diagnosis.instruction_problem(open_block, CANONICAL) == "kb block has no end marker"
    edited = CANONICAL.replace("holds durable facts", "holds other facts")
    assert diagnosis.instruction_problem(edited, CANONICAL) == (
        "block differs from the canonical block"
    )


def test_the_canonical_block_is_found_inside_a_larger_file() -> None:
    surrounding = "# My notes\n\n" + CANONICAL + "\nmore\n"

    assert diagnosis.instruction_problem(surrounding, CANONICAL) is None


def test_a_block_without_the_policy_line_is_accepted_only_as_the_named_form() -> None:
    bare = setup_rules.instruction_block_without_policy()
    wrong_root = CANONICAL.replace("/data/content/AGENTS.md", "/other/AGENTS.md")

    assert diagnosis.instruction_problem(bare, CANONICAL, bare) is None
    assert diagnosis.instruction_problem(bare, CANONICAL) == (
        "block differs from the canonical block"
    )
    assert diagnosis.instruction_problem(wrong_root, CANONICAL, bare) == (
        "block differs from the canonical block"
    )


def test_claude_rules_missing_broader_and_colon_form() -> None:
    assert diagnosis.claude_allow_problems(None, sys.platform) == ("no permissions.allow list",)
    assert diagnosis.claude_allow_problems(CLAUDE_RULES, sys.platform) == ()
    colon = [rule.replace(" *)", ":*)") for rule in CLAUDE_RULES]
    assert diagnosis.claude_allow_problems(colon, sys.platform) == ()
    partial = diagnosis.claude_allow_problems([*CLAUDE_RULES[1:], "Bash(kb *)"], sys.platform)
    assert partial[0] == "missing Bash(kb recall *)"
    assert "broader Bash(kb *)" in partial
    bash_only = [rule for rule in CLAUDE_RULES if rule.startswith("Bash(")]
    bash_only_problems = diagnosis.claude_allow_problems(bash_only, sys.platform)
    if sys.platform == "win32":
        assert bash_only_problems[0] == "missing PowerShell(kb evidence *)"
        powershell = diagnosis.claude_allow_problems(
            [*CLAUDE_RULES, "PowerShell(kb *)"], sys.platform
        )
        assert powershell == ("broader PowerShell(kb *)",)
    else:
        assert bash_only_problems == ()
        assert (
            diagnosis.claude_allow_problems([*CLAUDE_RULES, "PowerShell(kb *)"], sys.platform) == ()
        )
    none = diagnosis.claude_allow_problems(["Bash(npm test *)"], sys.platform)
    assert none[-1] == f"missing {sorted(CLAUDE_RULES)[-1]}"


def test_codex_rules_missing_broader_and_decision_aware() -> None:
    assert diagnosis.codex_allow_problems(None) == ("no rules files",)
    assert diagnosis.codex_allow_problems(None, ("kb.rules",)) == (
        "kb.rules is a symbolic link, which Codex skips",
        "no rules files",
    )
    complete = setup_rules.allow_codex()
    assert diagnosis.codex_allow_problems(complete) == ()
    prompted = complete.replace('"gap"], decision = "allow"', '"gap"], decision = "prompt"')
    assert diagnosis.codex_allow_problems(prompted) == ("missing kb gap",)
    broader = complete + 'prefix_rule(pattern = ["kb"], decision = "allow")\n'
    assert diagnosis.codex_allow_problems(broader) == ("broader kb",)
    unrelated = complete + 'prefix_rule(pattern = ["git", "status"], decision = "allow")\n'
    assert diagnosis.codex_allow_problems(unrelated) == ()
    no_decision = complete.replace('decision = "allow"', 'justification = "x"')
    assert diagnosis.codex_allow_problems(no_decision) == ()
    preamble = complete.split("prefix_rule(")[0]
    assert diagnosis.codex_allow_problems(preamble) == tuple(
        f"missing kb {word}" for word in setup_rules.WORKING_COMMANDS
    )
    pattern_less = 'prefix_rule(decision = "allow")\n' + complete
    assert diagnosis.codex_allow_problems(pattern_less) == ()


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_antigravity_permissions_flag_only_broader_kb_grants(platform: str) -> None:
    working = setup_rules.antigravity_permissions(platform)
    narrower = ("command(kb recall backups)", "command(kb facts list --here)")
    unrelated = ("command(git push)", "command(kb-other)", "read_file(/tmp)")
    assert diagnosis.antigravity_allow_problems([*working, *narrower, *unrelated]) == ()

    broader = ("command(kb facts)", "command(kb sync)", "command(kb)", "command(regex:kb( .*)?)")
    assert diagnosis.antigravity_allow_problems([*working, *broader]) == tuple(
        f"broader {permission}" for permission in broader
    )


def test_the_allow_check_names_only_the_fixes_that_apply() -> None:
    claude = diagnosis.allow_rules_check({"claude": ("missing x",), "antigravity": ()})
    antigravity = diagnosis.allow_rules_check({"claude": (), "antigravity": ("broader y",)})
    both = diagnosis.allow_rules_check({"claude": ("missing x",), "antigravity": ("broader y",)})

    assert claude.fix and "Antigravity" not in claude.fix
    assert antigravity.fix and "kb setup --agents" not in antigravity.fix
    assert "kb setup --print allow-antigravity" in antigravity.fix
    assert both.fix == f"{claude.fix}; {antigravity.fix}"


def test_an_antigravity_rule_must_match_the_package() -> None:
    rule = setup_rules.antigravity_rule()
    assert diagnosis.antigravity_rule_problem(rule) is None
    assert diagnosis.antigravity_rule_problem(rule.replace("\n", "\r\n")) is None
    assert "no rules/kb.md" in (diagnosis.antigravity_rule_problem(None) or "")
    assert "differs" in (diagnosis.antigravity_rule_problem(rule + "more\n") or "")


def test_skills_check_names_the_fix_for_unmanaged_paths() -> None:
    finding = ("Codex curate is not managed",)
    assert diagnosis.skills_check(finding, foreign=True) == Check(
        "skills",
        "warn",
        "Codex curate is not managed",
        "move unmanaged skill paths aside, then run kb setup",
    )


def test_a_dirty_run_with_a_clean_worktree_now_is_a_warning() -> None:
    check = diagnosis.sync_check(record("dirty", NOW, None), None, NOW, ((), ()))

    assert check == Check(
        "sync", "warn", "last run ended dirty; the worktree is clean now", "run kb sync"
    )


def test_a_change_outside_any_batch_fails_and_names_its_paths() -> None:
    paths = [f"observations/pending/{index}.md" for index in range(7)]

    check = diagnosis.sync_check(
        record("dirty", NOW, None), None, NOW + timedelta(minutes=30), (paths, paths)
    )

    assert check.state == "fail"
    assert check.message == (
        "no exchange with origin since 2026-10-26T12:00:00Z (30 minutes ago); "
        "changed outside any curation batch: observations/pending/0.md, "
        "observations/pending/1.md, observations/pending/2.md, observations/pending/3.md, "
        "observations/pending/4.md, and 2 more"
    )
    assert check.fix is not None and "record a new one" in check.fix


def test_an_open_batch_warns_until_it_holds_sync_back_too_long() -> None:
    changed = ["knowledge/a.md", "observations/batches/B.json"]
    dirty = record("dirty", NOW, None)

    recent = diagnosis.sync_check(dirty, None, NOW + timedelta(hours=4), (changed, []))
    stalled = diagnosis.sync_check(dirty, None, NOW + timedelta(hours=5), (changed, []))
    unknown = diagnosis.sync_check(record("dirty", None, None), None, NOW, (changed, []))

    assert recent.state == "warn"
    assert recent.message == (
        "no exchange with origin since 2026-10-26T12:00:00Z (4 hours ago); "
        "an open curation batch holds 2 changed path(s)"
    )
    assert stalled.state == "fail"
    assert stalled.message.startswith("no exchange with origin since 2026-10-26T12:00:00Z (5 hours")
    assert unknown.state == "fail"
    assert unknown.message.startswith("no exchange with origin recorded;")
