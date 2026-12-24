"""File validation, permission plans and atomic agent updates."""

import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kb import agent_setup, lock, secrets, setup_rules
from kb.errors import KbError


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    git = tmp_path / "git"
    git.mkdir()
    monkeypatch.setattr(lock, "git_dir", lambda root, command: git)
    return {"CLAUDE_CONFIG_DIR": str(tmp_path / "claude"), "CODEX_HOME": str(tmp_path / "codex")}


def test_retired_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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
    preview = capsys.readouterr().out
    assert "  - Bash(kb retired *)" in preview
    assert f"  - {setup_rules.codex_rule('retired')}" in preview
    assert all("retired" not in edit.after for edit in edits if edit.path.suffix != ".md")
    assert any(
        "PowerShell(kb facts list *)" in edit.grants for edit in edits if edit.path.suffix != ".md"
    )


def test_documented_working_commands() -> None:
    readme = (Path(__file__).parents[2] / "README.md").read_text(encoding="utf-8")
    section = readme.split("### `kb setup --print`", 1)[1].split("\n### ", 1)[0]
    for command in setup_rules.WORKING_COMMANDS:
        assert f"`{command}`" in section


def test_recheck_after_review(tmp_path: Path, host: dict[str, str]) -> None:
    edits = agent_setup.plan(tmp_path, host, sys.platform)
    path = Path(host["CLAUDE_CONFIG_DIR"]) / "settings.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text("{}")
    with pytest.raises(KbError, match="changed during setup"):
        agent_setup.install(tmp_path, edits, 1, set())
    assert path.read_text() == "{}"
    assert not (Path(host["CODEX_HOME"]) / "AGENTS.md").exists()


def test_atomic_failure(
    tmp_path: Path, host: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = Path(host["CLAUDE_CONFIG_DIR"]) / "CLAUDE.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text("custom")
    edits = agent_setup.plan(tmp_path, host, sys.platform)

    def refuse(source: Path, target: Path) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(PermissionError, match="locked"):
        agent_setup.install(tmp_path, edits, 1, set())
    assert path.read_text() == "custom"
    assert not list(path.parent.glob(".kb-*.tmp"))


@pytest.mark.parametrize("kind", ["directory", "hardlink", "read-only"])
def test_refuse_unwritable_or_shared_target(
    tmp_path: Path, host: dict[str, str], kind: str
) -> None:
    path = Path(host["CLAUDE_CONFIG_DIR"]) / "settings.json"
    path.parent.mkdir()
    if kind == "directory":
        path.mkdir()
    else:
        path.write_text("{}")
        if kind == "hardlink":
            (tmp_path / "other").hardlink_to(path)
        else:
            path.chmod(0o400)
    try:
        with pytest.raises(KbError, match=r"regular file|read-only"):
            agent_setup.plan(tmp_path, host, sys.platform)
    finally:
        if kind == "read-only":
            path.chmod(0o600)


def test_secret_scan_precedes_writes(
    tmp_path: Path, host: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    edits = agent_setup.plan(tmp_path, host, sys.platform)
    monkeypatch.setattr(secrets, "findings", lambda directory, text: [("secret", 1)])
    with pytest.raises(KbError, match="possible secret"):
        agent_setup.install(tmp_path, edits, 1, set())
    assert not any(edit.path.exists() for edit in edits)


def test_partial_failure_reports_only_installed_paths(
    tmp_path: Path,
    host: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    edits = agent_setup.plan(tmp_path, host, sys.platform)
    installed: set[Path] = set()
    replace = Path.replace

    def fail_second(source: Path, target: Path) -> Path:
        if target == edits[1].path:
            raise PermissionError("locked")
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", fail_second)
    with pytest.raises(PermissionError, match="locked"):
        agent_setup.install(tmp_path, edits, 1, installed)
    agent_setup.report(host, edits, installed)
    report = capsys.readouterr().out
    assert f"Agent: created {edits[0].path}" in report
    assert report.count("Agent: refused") == 3
    assert installed == {edits[0].path}


def test_junction_without_path_is_junction(
    tmp_path: Path, host: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(host["CODEX_HOME"])
    root.mkdir()
    rules = root / "rules"
    rules.mkdir()
    lstat = Path.lstat

    def fake_lstat(path: Path) -> object:
        if path == rules:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    monkeypatch.delattr(Path, "is_junction", raising=False)
    with pytest.raises(KbError, match="refusing linked agent path"):
        agent_setup.plan(tmp_path, host, "win32")
