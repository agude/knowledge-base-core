"""Opt-in host setup against isolated agent homes."""

import codecs
import json
import subprocess
import sys
from pathlib import Path

import pytest

from kb import setup_rules

from .harness import Kb, kb_executable


def snapshot(root: Path) -> dict[Path, bytes | None]:
    return {p: p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


def test_preview_approval_and_repeat(git_kb: Kb) -> None:
    kb = git_kb
    env = {
        "CLAUDE_CONFIG_DIR": str(kb.home / "claude-custom"),
        "CODEX_HOME": str(kb.home / "codex-custom"),
    }
    args = (
        "setup",
        "--agents",
        "--content",
        str(kb.content),
        "--kb",
        str(kb_executable(kb.home / "bin")),
    )
    before = snapshot(kb.home.parent)
    preview = kb(*args, "--dry-run", env=env)
    assert preview.returncode == 0, preview.stderr
    assert "Bash(kb facts settle *)" in preview.stdout
    assert '["kb", "facts", "settle"]' in preview.stdout
    assert snapshot(kb.home.parent) == before
    denied = kb(*args, stdin="no\n", env=env)
    assert denied.returncode == 1
    assert denied.stdout.count("Agent: refused") == 4
    assert snapshot(kb.home.parent) == before
    first = kb(*args, stdin="yes\n", env=env)
    assert first.returncode == 0, first.stderr
    assert first.stdout.count("Agent: created") == 4
    assert (kb.home / "codex-custom/rules/kb.rules").read_text() == setup_rules.allow_codex()
    report = kb("doctor", env=env)
    for check in ("instructions", "skills", "allow-rules"):
        assert f"PASS {check}:" in report.stdout, report.stdout
    installed = snapshot(kb.home.parent)
    repeat = kb(*args, stdin="", env=env)
    assert repeat.returncode == 0, repeat.stderr
    assert repeat.stdout.count("Agent: unchanged") == 4
    assert snapshot(kb.home.parent) == installed


def test_upgrade_seven_commands(git_kb: Kb) -> None:
    kb = git_kb
    claude, codex = kb.claude_config_dir, kb.codex_home
    claude.mkdir(exist_ok=True)
    (codex / "rules").mkdir(parents=True, exist_ok=True)
    md = claude / "CLAUDE.md"
    md.write_bytes(b"custom\r\n<!-- kb:begin -->\r\nold\r\n<!-- kb:end -->\r\nafter")
    (codex / "AGENTS.md").write_bytes(b"custom")
    settings = claude / "settings.json"
    old = [r for r in setup_rules.claude_rules(sys.platform) if " facts " not in r]
    settings.write_text(
        json.dumps({"other": 42, "permissions": {"deny": ["Read"], "allow": ["Edit", *old]}})
    )
    rules = codex / "rules/kb.rules"
    rules.write_text("\n".join(setup_rules.allow_codex().splitlines()[:8]) + "\n")
    args = ("setup", "--kb", str(kb_executable(kb.home / "bin")))
    original = settings.read_bytes()
    assert kb(*args).returncode == 0
    assert settings.read_bytes() == original
    result = kb(*args, "--agents", stdin="y\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("Agent: updated") == 4
    assert "Bash(kb recall *)" not in result.stdout
    assert "Bash(kb facts settle *)" in result.stdout
    assert rules.read_text() == setup_rules.allow_codex()
    assert md.read_bytes().startswith(b"custom\r\n<!-- kb:begin -->\r\n")
    assert md.read_bytes().endswith(b"<!-- kb:end -->\r\nafter")
    assert b"old\r\n" not in md.read_bytes()
    assert (codex / "AGENTS.md").read_bytes().startswith(b"custom\n<!-- kb:begin -->")
    expected = json.loads(settings.read_text())
    assert expected["other"] == 42
    assert expected["permissions"]["deny"] == ["Read"]
    assert sorted(expected["permissions"]["allow"]) == sorted(
        ["Edit", *setup_rules.claude_rules(sys.platform)]
    )


@pytest.mark.parametrize(
    ("name", "text"),
    [
        (".claude/settings.json", "{"),
        (".claude/settings.json", '{"permissions":{},"permissions":{}}'),
        (".claude/settings.json", '{"permissions":{"allow":"all"}}'),
        (".claude/settings.json", '{"permissions":{"allow":["Bash(kb *)"]}}'),
        (".claude/CLAUDE.md", "<!-- kb:begin -->"),
        (".codex/AGENTS.md", "<!-- kb:begin -->\n<!-- kb:end -->\n" * 2),
        (".codex/AGENTS.md", "# Managed by dotfiles"),
        (".codex/rules/kb.rules", "custom_rule()"),
    ],
)
def test_preflight_refuses_without_changes(git_kb: Kb, name: str, text: str) -> None:
    path = git_kb.home / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    before = snapshot(git_kb.home.parent)
    result = git_kb("setup", "--agents", stdin="yes\n")
    assert result.returncode == 1 and str(path) in result.stderr
    assert snapshot(git_kb.home.parent) == before
    if "Bash(kb *)" in text:
        assert "broader Bash(kb *)" in result.stderr


def test_refuse_linked_host(git_kb: Kb) -> None:
    target = git_kb.home / "external"
    target.mkdir()
    link = git_kb.home / "host"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    result = git_kb("setup", "--agents", env={"CODEX_HOME": str(link)}, stdin="yes\n")
    assert result.returncode == 1 and str(link) in result.stderr
    assert not list(target.iterdir())


def test_bom_upgrade_and_instruction_only_refresh(git_kb: Kb) -> None:
    kb = git_kb
    claude = kb.claude_config_dir / "CLAUDE.md"
    codex = kb.codex_home / "AGENTS.md"
    settings = kb.claude_config_dir / "settings.json"
    rules = kb.codex_home / "rules/kb.rules"
    rules.parent.mkdir()
    old_block = codecs.BOM_UTF8 + b"<!-- kb:begin -->\r\nold\r\n<!-- kb:end -->\r\n"
    for path in (claude, codex):
        path.write_bytes(old_block)
    settings.write_text('{"label":"café 東京"}', encoding="utf-8-sig")
    rules.write_text(setup_rules.CODEX_RULES_HEADER + "\n", encoding="utf-8-sig")
    args = ("setup", "--agents", "--kb", str(kb_executable(kb.home / "bin")))
    result = kb(*args, stdin="yes\n")
    assert result.returncode == 0, result.stderr
    for path in (claude, codex, settings, rules):
        assert path.read_bytes().startswith(codecs.BOM_UTF8)
    assert "café 東京" in settings.read_text(encoding="utf-8-sig")
    report = kb("doctor")
    assert "PASS instructions:" in report.stdout
    assert "PASS allow-rules:" in report.stdout
    claude.write_bytes(old_block)
    refresh = kb(*args, stdin="")
    assert refresh.returncode == 0, refresh.stderr
    assert "Grant the new" not in refresh.stdout
    assert refresh.stdout.count("Agent: unchanged") == 3
    assert claude.read_bytes() == codex.read_bytes() != old_block


def test_invalid_parent_stops_setup(git_kb: Kb) -> None:
    parent = git_kb.codex_home / "rules"
    parent.write_text("not a directory")
    before = snapshot(git_kb.home.parent)
    result = git_kb("setup", "--agents", stdin="yes\n")
    assert result.returncode == 1 and str(parent) in result.stderr
    assert "Grant the new" not in result.stdout
    assert snapshot(git_kb.home.parent) == before


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction")
def test_refuse_windows_junction(git_kb: Kb) -> None:
    external = git_kb.home / "external"
    external.mkdir()
    link = git_kb.codex_home / "rules"
    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(external)], check=True)
    try:
        result = git_kb("setup", "--agents", stdin="yes\n")
        assert result.returncode == 1 and str(link) in result.stderr
        assert not list(external.iterdir())
    finally:
        link.rmdir()


@pytest.mark.parametrize("extra", [(), ("--dry-run",)])
def test_validate_init_before_approval(kb: Kb, extra: tuple[str, ...]) -> None:
    before = snapshot(kb.home.parent)
    for target, problem in [(kb.content, "empty directory"), (kb.home / "new", "does not run")]:
        result = kb(
            "setup",
            "--agents",
            "--init",
            str(target),
            "--kb",
            str(kb.home / "missing"),
            *extra,
            stdin="yes\n",
        )
        assert result.returncode == 1 and problem in result.stderr, result.stderr
        assert "Grant the new" not in result.stdout
        assert snapshot(kb.home.parent) == before


def test_init_preview_and_install(kb: Kb) -> None:
    target = kb.home / "new"
    args = ("setup", "--agents", "--init", str(target), "--kb", str(kb_executable(kb.home / "bin")))
    before = snapshot(kb.home.parent)
    preview = kb(*args, "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert snapshot(kb.home.parent) == before
    result = kb(*args, stdin="yes\n")
    assert result.returncode == 0, result.stderr
    assert setup_rules.policy_import(str(target.resolve())) in (
        kb.codex_home / "AGENTS.md"
    ).read_text(encoding="utf-8")


def test_refuse_dry_run_alone_and_skip_agent_writes_after_hook_failure(git_kb: Kb) -> None:
    before = snapshot(git_kb.home.parent)
    assert git_kb("setup", "--dry-run").returncode != 0
    assert snapshot(git_kb.home.parent) == before
    result = git_kb("setup", "--agents", "--kb", str(git_kb.home / "missing"), stdin="yes\n")
    assert result.returncode == 1
    assert "Grant the new" in result.stdout
    assert result.stdout.count("Agent: refused") == 4
    assert not (git_kb.claude_config_dir / "settings.json").exists()
    assert not (git_kb.codex_home / "AGENTS.md").exists()
