"""End-to-end checks of `kb doctor`: a configured machine passes, each removed fact is named, and
doctor writes nothing.

The installed hook and the Git checks are POSIX-only in these fixtures, as the hook tests are.
"""

import hashlib
import json
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

import pytest

from .harness import FIXTURE_TRANSCRIPTS, Kb, kb_executable, run_git

SINCE = "2026-10-24T00:00:00Z"
CHECKS = (
    "version",
    "config",
    "content",
    "gitattributes",
    "hook",
    "curation",
    "sync",
    "cache",
    "scheduler",
    "capture",
    "instructions",
    "skills",
    "allow-rules",
)


def set_mtime(path: Path, timestamp: str) -> None:
    """Set a file's modification time to a fixed UTC instant."""
    moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
    os.utime(path, (moment, moment))


def shim(kb: Kb) -> Path:
    return kb_executable(kb.home / "bin")


def write_config(kb: Kb, harvest: bool = True) -> None:
    kb.config_file.parent.mkdir(parents=True, exist_ok=True)
    lines = [f'content = "{kb.content.as_posix()}"']
    if harvest:
        lines.append(f"harvest_since = {SINCE}")
    kb.config_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def systemctl(kb: Kb, enabled: str = "enabled", active: str = "active") -> dict[str, str | None]:
    """A fake systemctl first on PATH, answering the two questions that doctor asks."""
    directory = kb.home / "bin"
    directory.mkdir(parents=True, exist_ok=True)
    tool = directory / "systemctl"
    tool.write_text(
        f'#!/bin/sh\ncase "$2" in\n  is-enabled) echo {enabled} ;;\n  is-active) echo {active} ;;\nesac\n',
        encoding="utf-8",
    )
    tool.chmod(0o755)
    return {"PATH": f"{directory}{os.pathsep}{os.environ.get('PATH', '')}"}


def configured(kb: Kb) -> dict[str, str | None]:
    """Make a fixture repository a fully configured machine, and return the doctor environment."""
    write_config(kb)
    (kb.content / ".gitattributes").write_text("* text=auto eol=lf\n", encoding="utf-8")
    run_git(kb.content, "add", ".gitattributes")
    run_git(kb.content, "commit", "-q", "-m", "Add attributes")
    run_git(kb.content, "push", "-q", "origin", "main")
    assert kb("setup", "--content", str(kb.content), "--kb", str(shim(kb))).returncode == 0
    assert kb("sync").returncode == 0
    instructions = kb("setup", "--print", "instructions").stdout
    (kb.claude_config_dir / "CLAUDE.md").write_text(instructions, encoding="utf-8")
    (kb.codex_home / "AGENTS.md").write_text(instructions, encoding="utf-8")
    (kb.claude_config_dir / "settings.json").write_text(
        kb("setup", "--print", "allow-claude").stdout, encoding="utf-8"
    )
    (kb.codex_home / "rules").mkdir(parents=True)
    (kb.codex_home / "rules" / "kb.rules").write_text(
        kb("setup", "--print", "allow-codex").stdout, encoding="utf-8"
    )
    return systemctl(kb)


def doctor(kb: Kb, env: Mapping[str, str | None]) -> tuple[int, list[str]]:
    result = kb("doctor", env=env)
    return result.returncode, result.stdout.splitlines()


def digests(root: Path) -> dict[str, str]:
    """A SHA-256 for every file under root, including Git's metadata."""
    found: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            found[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


@pytest.mark.skipif(sys.platform == "win32", reason="doctor queries the real Task Scheduler")
def test_a_configured_machine_passes_every_check(remote_git_kb: Kb) -> None:
    env = configured(remote_git_kb)

    code, lines = doctor(remote_git_kb, env)

    assert code == 0, lines
    assert [line.split(":", 1)[0] for line in lines] == [f"PASS {name}" for name in CHECKS]


def test_a_block_printed_through_a_linked_content_path_matches_doctor(
    remote_git_kb: Kb,
) -> None:
    env = configured(remote_git_kb)
    link = remote_git_kb.home / "content-link"
    link.symlink_to(remote_git_kb.content, target_is_directory=True)
    linked = {**env, "KB_CONTENT": str(link)}
    instructions = remote_git_kb("setup", "--print", "instructions", env=linked).stdout
    (remote_git_kb.claude_config_dir / "CLAUDE.md").write_text(instructions, encoding="utf-8")

    code, lines = doctor(remote_git_kb, linked)

    assert code == 0, lines
    assert "PASS instructions: each host's global file has the canonical block" in lines


def test_a_doctor_run_leaves_every_file_and_the_index_unchanged(remote_git_kb: Kb) -> None:
    env = configured(remote_git_kb)
    before = digests(remote_git_kb.home) | digests(remote_git_kb.content)

    doctor(remote_git_kb, env)

    assert (digests(remote_git_kb.home) | digests(remote_git_kb.content)) == before
    assert not (remote_git_kb.content / ".git" / "index.lock").exists()


def _no_config(kb: Kb) -> dict[str, str | None]:
    kb.config_file.unlink()
    return {"KB_CONTENT": None}


def _no_hook(kb: Kb) -> dict[str, str | None]:
    (kb.content / ".git" / "hooks" / "pre-commit").unlink()
    return {}


def _no_record(kb: Kb) -> dict[str, str | None]:
    (kb.content / ".git" / "kb" / "sync-state.json").unlink()
    return {}


def _attributes(kb: Kb) -> dict[str, str | None]:
    (kb.content / ".gitattributes").write_text("* text=auto\n", encoding="utf-8")
    return {}


def _no_origin(kb: Kb) -> dict[str, str | None]:
    run_git(kb.content, "remote", "remove", "origin")
    return {}


def _dirty(kb: Kb) -> dict[str, str | None]:
    (kb.content / "scratch.txt").write_text("local\n", encoding="utf-8")
    return {}


def _timer_off(kb: Kb) -> dict[str, str | None]:
    return systemctl(kb, enabled="disabled", active="inactive")


def _capture_off(kb: Kb) -> dict[str, str | None]:
    write_config(kb, harvest=False)
    return {}


def _instructions_missing(kb: Kb) -> dict[str, str | None]:
    (kb.claude_config_dir / "CLAUDE.md").write_text("Other notes.\n", encoding="utf-8")
    return {}


def _allow_missing(kb: Kb) -> dict[str, str | None]:
    (kb.claude_config_dir / "settings.json").write_text(
        json.dumps({"permissions": {"allow": ["Bash(kb recall *)"]}}), encoding="utf-8"
    )
    return {}


def _allow_broader(kb: Kb) -> dict[str, str | None]:
    settings = json.loads((kb.claude_config_dir / "settings.json").read_text(encoding="utf-8"))
    settings["permissions"]["allow"].append("Bash(kb *)")
    (kb.claude_config_dir / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    return {}


def _sync_failed(kb: Kb) -> dict[str, str | None]:
    record = kb.content / ".git" / "kb" / "sync-state.json"
    data = json.loads(record.read_text(encoding="utf-8"))
    data.update(last_outcome="error", message="sync: push origin/main failed: rejected")
    record.write_text(json.dumps(data), encoding="utf-8")
    return {}


def _old_transcript(kb: Kb) -> dict[str, str | None]:
    destination = kb.claude_config_dir / "projects" / "demo" / "main.jsonl"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        FIXTURE_TRANSCRIPTS / "claude" / "projects" / "demo" / "main.jsonl", destination
    )
    set_mtime(destination, "2026-09-01T00:00:00Z")
    return {}


Mutation = Callable[[Kb], dict[str, str | None]]
REMOVALS: list[tuple[str, Mutation, str, int]] = [
    ("no content setting", _no_config, "FAIL config: knowledge base: no content repository", 1),
    ("hook absent", _no_hook, "FAIL hook: absent", 1),
    ("no sync record", _no_record, "FAIL sync: No record", 1),
    ("attributes differ", _attributes, "WARN gitattributes: text=auto, eol=unspecified", 0),
    ("no origin", _no_origin, "FAIL content: no origin remote", 1),
    ("worktree dirty", _dirty, "WARN content: 1 changed path(s) in the worktree", 0),
    ("timer disabled", _timer_off, "WARN scheduler: kb-sync.timer is disabled and inactive", 0),
    ("capture off", _capture_off, "WARN capture: Capture disabled (harvest_since unset)", 0),
    ("no instruction block", _instructions_missing, "WARN instructions: claude: no kb block", 0),
    (
        "allow rules missing",
        _allow_missing,
        "WARN allow-rules: claude: missing Bash(kb evidence *)",
        0,
    ),
    ("broader allow rule", _allow_broader, "broader Bash(kb *)", 0),
    (
        "last sync failed",
        _sync_failed,
        "WARN sync: last run ended error: sync: push origin/main",
        0,
    ),
    (
        "ready transcript older than 20 days",
        _old_transcript,
        "1 ready transcript(s) older than 20 days",
        0,
    ),
]


@pytest.mark.parametrize(
    ("label", "mutate", "expected", "code"), REMOVALS, ids=[r[0] for r in REMOVALS]
)
def test_each_removed_fact_is_named_with_its_fix_and_the_right_exit_status(
    remote_git_kb: Kb,
    label: str,
    mutate: Mutation,
    expected: str,
    code: int,
) -> None:
    if label == "timer disabled" and sys.platform == "win32":
        pytest.skip("doctor queries the real Task Scheduler")
    env: dict[str, str | None] = dict(configured(remote_git_kb))
    env.update(mutate(remote_git_kb))

    result = remote_git_kb("doctor", env=env)

    assert result.returncode == code, (label, result.stdout)
    lines = result.stdout.splitlines()
    named = [index for index, line in enumerate(lines) if expected in line]
    assert named, (label, result.stdout)
    assert lines[named[0] + 1].startswith("  fix: "), (label, result.stdout)


def test_a_ready_transcript_is_counted_with_the_retention_it_is_facing(remote_git_kb: Kb) -> None:
    env = configured(remote_git_kb)
    _old_transcript(remote_git_kb)

    result = remote_git_kb("doctor", env=env)

    assert result.returncode == 0, result.stdout
    assert (
        "WARN capture: 1 ready transcript(s) older than 20 days; Claude Code keeps transcripts "
        "for 30 days (default); Codex retention is unknown"
    ) in result.stdout


def test_doctor_warns_when_sync_is_held_by_an_unpublished_batch(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    env = configured(kb)
    page = kb.content / "knowledge/workflow.md"
    page.write_text(
        "---\ntitle: Workflow\nupdated: 2026-10-20\n---\n# Workflow\n\nOriginal.\n",
        encoding="utf-8",
    )
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Add workflow page")
    run_git(kb.content, "push", "-q", "origin", "main")
    started = kb("curate", "start", "--pages", "knowledge/workflow.md")
    assert started.returncode == 0, started.stderr
    run = started.stdout.splitlines()[0].removeprefix("Created batch: ")
    page.write_text(page.read_text(encoding="utf-8") + "\nBatch change.\n", encoding="utf-8")
    local = kb("curate", "finish", run, "--no-push")
    assert local.returncode == 0, local.stderr

    held = kb("sync")

    assert held.returncode == 0, held.stderr
    state = json.loads((kb.content / ".git/kb/sync-state.json").read_text(encoding="utf-8"))
    assert state["last_outcome"] == "held"
    assert state["message"] == f"batch {run} is committed locally but unpublished"
    checked, lines = doctor(kb, env)
    assert checked == 0
    assert any(f"WARN sync: last run ended held: batch {run}" in line for line in lines)
    assert any(f"fix: run kb curate finish {run}" in line for line in lines)
    curation_warning = next(line for line in lines if f"WARN curation: batch {run}" in line)
    assert f"kb curate finish {run}" in curation_warning


def test_doctor_reports_a_curation_ref_without_a_manifest(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    env = configured(kb)
    run = "20261026T120000-deadbeef"
    run_git(kb.content, "update-ref", f"refs/kb/curate/{run}/upstream", "HEAD")

    checked, lines = doctor(kb, env)

    assert checked == 0
    assert any(
        f"WARN curation: orphaned curation ref refs/kb/curate/{run}/upstream" in line
        for line in lines
    )
    assert any(
        f"kb curate abandon {run}" in line
        for line in lines
        if f"orphaned curation ref refs/kb/curate/{run}/upstream" in line
    )


def test_doctor_does_not_call_a_batch_in_another_worktree_orphaned(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    env = configured(kb)
    page = kb.content / "knowledge/workflow.md"
    page.write_text(
        "---\ntitle: Workflow\nupdated: 2026-10-20\n---\n# Workflow\n\nOriginal.\n",
        encoding="utf-8",
    )
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Add workflow page")
    run_git(kb.content, "push", "-q", "origin", "main")
    started = kb("curate", "start", "--pages", "knowledge/workflow.md")
    assert started.returncode == 0, started.stderr
    run = started.stdout.splitlines()[0].removeprefix("Created batch: ")
    second = kb.home / "second-worktree"
    run_git(kb.content, "worktree", "add", "-q", "-b", "side", str(second), "HEAD")

    checked, lines = doctor(kb, {**env, "KB_CONTENT": str(second)})

    assert checked == 0
    assert not any(f"orphaned curation ref refs/kb/curate/{run}/" in line for line in lines)


def test_doctor_names_refs_left_after_a_plain_push_and_finish_clears_them(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    env = configured(kb)
    page = kb.content / "knowledge/workflow.md"
    page.write_text(
        "---\ntitle: Workflow\nupdated: 2026-10-20\n---\n# Workflow\n\nOriginal.\n",
        encoding="utf-8",
    )
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Add workflow page")
    run_git(kb.content, "push", "-q", "origin", "main")
    started = kb("curate", "start", "--pages", "knowledge/workflow.md")
    assert started.returncode == 0, started.stderr
    run = started.stdout.splitlines()[0].removeprefix("Created batch: ")
    page.write_text(page.read_text(encoding="utf-8") + "\nBatch change.\n", encoding="utf-8")
    committed = kb("curate", "finish", run, "--no-push")
    assert committed.returncode == 0, committed.stderr
    run_git(kb.content, "push", "-q", "origin", "main")

    checked, lines = doctor(kb, env)

    assert checked == 0
    ref_warning = next(line for line in lines if f"batch {run} has curation refs" in line)
    assert f"refs/kb/curate/{run}/base" in ref_warning
    assert f"refs/kb/curate/{run}/upstream" in ref_warning
    assert f"kb curate finish {run}" in ref_warning

    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    remaining = run_git(kb.content, "for-each-ref", "--format=%(refname)", f"refs/kb/curate/{run}")
    assert remaining == ""
