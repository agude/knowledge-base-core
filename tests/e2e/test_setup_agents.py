"""Opt-in host setup against isolated agent homes."""

import json
import sys
from pathlib import Path

import pytest

from kb import agent_setup, setup_rules
from kb.errors import KbError

from .harness import Kb, kb_executable


def snapshot(home: Path) -> dict[Path, bytes | None]:
    return {p: p.read_bytes() if p.is_file() else None for p in home.rglob("*")}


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
    before = snapshot(kb.home)
    preview = kb(*args, "--dry-run", env=env)
    assert preview.returncode == 0, preview.stderr
    assert "Bash(kb facts settle *)" in preview.stdout
    assert '["kb", "facts", "settle"]' in preview.stdout
    assert snapshot(kb.home) == before
    denied = kb(*args, stdin="no\n", env=env)
    assert denied.returncode == 1
    assert denied.stdout.count("Agent: refused") == 4
    assert snapshot(kb.home) == before
    first = kb(*args, stdin="yes\n", env=env)
    assert first.returncode == 0, first.stderr
    assert first.stdout.count("Agent: created") == 4
    assert (kb.home / "codex-custom/rules/kb.rules").read_text() == setup_rules.allow_codex()
    report = kb("doctor", env=env)
    for check in ("instructions", "skills", "allow-rules"):
        assert f"PASS {check}:" in report.stdout, report.stdout
    installed = snapshot(kb.home)
    repeat = kb(*args, stdin="", env=env)
    assert repeat.returncode == 0, repeat.stderr
    assert repeat.stdout.count("Agent: unchanged") == 4
    assert snapshot(kb.home) == installed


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
    before = snapshot(git_kb.home)
    result = git_kb("setup", "--agents", stdin="yes\n")
    assert result.returncode == 1 and str(path) in result.stderr
    assert snapshot(git_kb.home) == before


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


def test_retired_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_setup, "RETIRED", ("retired",))
    (tmp_path / "settings.json").write_text(
        '{"permissions":{"allow":["Bash(kb retired *)","Edit"]}}'
    )
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules/kb.rules").write_text(
        setup_rules.allow_codex() + setup_rules.codex_rule("retired") + "\n"
    )
    edits = agent_setup.plan(
        tmp_path, {"CLAUDE_CONFIG_DIR": str(tmp_path), "CODEX_HOME": str(tmp_path)}, "win32"
    )
    assert all("retired" not in edit.after for edit in edits if edit.path.suffix != ".md")
    assert any(
        "PowerShell(kb facts list *)" in edit.grants for edit in edits if edit.path.suffix != ".md"
    )


def test_documented_working_commands() -> None:
    readme = (Path(__file__).parents[2] / "README.md").read_text(encoding="utf-8")
    section = readme.split("The working-agent commands are", 1)[1].split("No rule", 1)[0]
    for command in setup_rules.WORKING_COMMANDS:
        assert f"`{command}`" in section


def test_recheck_after_review(git_kb: Kb) -> None:
    kb = git_kb
    env = kb.environment({})
    edits = agent_setup.plan(kb.content, env, sys.platform)
    path = kb.claude_config_dir / "settings.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text("{}")
    with pytest.raises(KbError, match="changed during setup"):
        agent_setup.install(kb.content, edits, 1, set())
    assert path.read_text() == "{}"
    assert not (kb.codex_home / "AGENTS.md").exists()


def test_atomic_failure(git_kb: Kb, monkeypatch: pytest.MonkeyPatch) -> None:
    kb = git_kb
    path = kb.claude_config_dir / "CLAUDE.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text("custom")
    edits = agent_setup.plan(kb.content, kb.environment({}), sys.platform)

    def refuse(source: Path, target: Path) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(PermissionError, match="locked"):
        agent_setup.install(kb.content, edits, 1, set())
    assert path.read_text() == "custom"
    assert not list(path.parent.glob(".kb-*.tmp"))
