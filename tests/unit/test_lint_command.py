"""Tests for `kb lint` path handling and read-only behavior."""

import shutil
import socket
import subprocess
from pathlib import Path
from typing import NoReturn

import pytest

from kb import cli, lint, lock, model
from kb.commands import lint as lint_command
from kb.model import Document

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "content"


@pytest.mark.parametrize(
    ("relative", "target"),
    [
        ("knowledge/alias.md", "../page.md"),
        ("sources/.gitkeep", "missing"),
        ("questions/open", "../notes"),
    ],
)
def test_lint_reports_symlinks_in_published_areas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    relative: str,
    target: str,
) -> None:
    (tmp_path / "page.md").touch()
    notes = tmp_path / "notes"
    notes.mkdir()
    path = tmp_path / relative
    path.parent.mkdir()
    path.symlink_to(target, target_is_directory=relative == "questions/open")
    monkeypatch.setenv("KB_CONTENT", str(tmp_path))

    assert cli.main(["lint"]) == 1
    output = capsys.readouterr().out
    assert output == (
        f"{relative}:1: error: symlinks are not allowed in content\n"
        "Lint: 1 error, 0 warnings in 0 file(s)\n"
    )


def test_cli_strict_promotes_only_deprecation_warnings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    (knowledge / "example.md").write_text(
        "---\ntitle: Example\nupdated: 2026-10-20\n---\n"
        "# Example\n\n## Repeated\n\nText.\n\n## Repeated\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("KB_CONTENT", str(tmp_path))
    check_document = lint.check_document

    def check_with_deprecation(document: Document, *, strict: bool = False) -> list[lint.Finding]:
        return [
            *check_document(document, strict=strict),
            lint.Finding.deprecated(document.path, 7, "test-only syntax"),
        ]

    monkeypatch.setattr(lint, "check_document", check_with_deprecation)

    assert cli.main(["lint", "knowledge/example.md"]) == 0
    assert capsys.readouterr().out == (
        "knowledge/example.md:1: warning: V3: orphan page has no inbound links from other knowledge pages\n"
        "knowledge/example.md:7: warning: deprecated: test-only syntax\n"
        "knowledge/example.md:11: warning: duplicate H2 text: Repeated\n"
        "Lint: 0 errors, 3 warnings in 1 file(s)\n"
    )
    assert cli.main(["lint", "--strict"]) == 1
    assert capsys.readouterr().out == (
        "knowledge/example.md:1: warning: V3: orphan page has no inbound links from other knowledge pages\n"
        "knowledge/example.md:7: error: deprecated: test-only syntax\n"
        "knowledge/example.md:11: warning: duplicate H2 text: Repeated\n"
        "Lint: 1 error, 2 warnings in 1 file(s)\n"
    )


def test_no_path_groups_warnings_by_kind_and_prints_full_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    for name in ("First", "Second"):
        (knowledge / f"{name}.md").write_text(
            f"---\ntitle: {name}\nupdated: 2026-10-20\nverified: 2026-10-20\n---\n"
            f"# {name}\n## {name}\n## {name}\n",
            encoding="utf-8",
        )
    monkeypatch.setenv("KB_CONTENT", str(tmp_path))

    assert cli.main(["lint"]) == 0
    summary = (
        "warnings: V3: orphan page has no inbound links from other knowledge pages (2)\n"
        "warnings: deprecated: front matter verified (2)\n"
        "warnings: duplicate H2 text (2)\n"
    )
    hint = "Pass PATH or --verbose to see all findings.\n"
    assert capsys.readouterr().out == summary + "Lint: 0 errors, 6 warnings in 2 file(s)\n" + hint

    with (knowledge / "Second.md").open("a", encoding="utf-8") as article:
        article.write("# Another H1\n")
    error = "knowledge/Second.md:9: error: second H1 (one article, one H1)\n"
    totals = "Lint: 1 error, 6 warnings in 2 file(s)\n"
    assert cli.main(["lint"]) == 1
    assert capsys.readouterr().out == error + summary + totals + hint

    assert cli.main(["lint", "--verbose"]) == 1
    assert capsys.readouterr().out == (
        "knowledge/First.md:1: warning: V3: orphan page has no inbound links from other knowledge pages\n"
        "knowledge/First.md:4: warning: deprecated: front matter verified\n"
        "knowledge/First.md:8: warning: duplicate H2 text: First\n"
        "knowledge/Second.md:1: warning: V3: orphan page has no inbound links from other knowledge pages\n"
        "knowledge/Second.md:4: warning: deprecated: front matter verified\n"
        "knowledge/Second.md:8: warning: duplicate H2 text: Second\n" + error + totals
    )


def _tree_bytes(root: Path) -> dict[str, bytes]:
    """Return every file under a content root and its bytes."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_run_parses_each_path_once_and_does_not_write_or_use_external_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    content = tmp_path / "content"
    shutil.copytree(FIXTURE, content)
    source = content / "knowledge" / "rules" / "backups.md"
    source.write_text(
        source.read_text(encoding="utf-8") + "\n[existing](../infra/nas.md#restart-order)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("KB_CONTENT", str(content))
    monkeypatch.setenv("KB_TODAY", "2026-10-26")
    before = _tree_bytes(content)
    parsed: list[str] = []
    parse = model.parse

    def track_parse(relpath: str, text: str) -> Document:
        parsed.append(relpath)
        return parse(relpath, text)

    def forbidden(*args: object, **kwargs: object) -> NoReturn:
        pytest.fail("kb lint must not call Git, acquire locks, or use the network")

    monkeypatch.setattr(model, "parse", track_parse)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(lock, "acquire_kernel", forbidden)

    result = lint_command.run(["knowledge/rules/backups.md", "knowledge/rules/backups.md"])

    assert result == 0
    assert sorted(parsed) == sorted(
        path.relative_to(content).as_posix() for path in (content / "knowledge").rglob("*.md")
    )
    assert capsys.readouterr().out == (
        "knowledge/rules/backups.md:1: warning: V3: orphan page has no inbound links from other knowledge pages\n"
        "knowledge/rules/backups.md:6: warning: front-matter title differs from H1\n"
        "Lint: 0 errors, 2 warnings in 1 file(s)\n"
    )
    assert _tree_bytes(content) == before


def test_each_reference_target_is_parsed_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    content = tmp_path / "content"
    knowledge = content / "knowledge"
    knowledge.mkdir(parents=True)
    (knowledge / "target.md").write_text(
        "---\ntitle: Target\nupdated: 2026-10-20\n---\n# Target\n## Section\nText.\n",
        encoding="utf-8",
    )
    (knowledge / "source.md").write_text(
        "---\ntitle: Source\nupdated: 2026-10-20\n"
        "sources:\n  - knowledge/target.md#1\n  - knowledge/target.md#Section\n---\n"
        "# Source\n[one](target.md#section)\n[two](target.md#Section)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("KB_CONTENT", str(content))
    monkeypatch.setenv("KB_TODAY", "2026-10-26")
    parsed: list[str] = []
    parse = model.parse

    def track_parse(relpath: str, text: str) -> Document:
        parsed.append(relpath)
        return parse(relpath, text)

    monkeypatch.setattr(model, "parse", track_parse)

    result = lint_command.run(["knowledge/source.md"])

    assert result == 0
    assert parsed == ["knowledge/source.md", "knowledge/target.md"]
    assert capsys.readouterr().out == (
        "knowledge/source.md:1: warning: V3: orphan page has no inbound links from other knowledge pages\n"
        "knowledge/source.md:4: warning: deprecated: front matter sources\n"
        "Lint: 0 errors, 2 warnings in 1 file(s)\n"
    )


def test_path_lint_limits_v6_to_questions_related_by_context_or_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    content = tmp_path / "content"
    knowledge = content / "knowledge"
    knowledge.mkdir(parents=True)
    for name in ("selected", "other"):
        (knowledge / f"{name}.md").write_text(
            f"---\ntitle: {name}\nupdated: 2026-10-20\n---\n\n#{name}\n",
            encoding="utf-8",
        )
    questions = content / "questions/open"
    questions.mkdir(parents=True)
    for name, context in (
        ("related", "knowledge/selected.md"),
        ("unrelated", "knowledge/other.md"),
    ):
        (questions / f"{name}.md").write_text(
            "---\ntitle: Conflict\n"
            f"context: {context}\n"
            "kind: conflict\ntarget: knowledge/other.md#missing\nclaims:\n"
            '  - {"text": "First", "source": "Alex, 2026-10-20"}\n'
            '  - {"text": "Second", "source": "Alex, 2026-10-21"}\n'
            "---\n\nTwo values.\n",
            encoding="utf-8",
        )
    monkeypatch.setenv("KB_CONTENT", str(content))

    result = lint_command.run(["knowledge/selected.md"])
    output = capsys.readouterr().out

    assert result == 1
    assert "questions/open/related.md" in output
    assert "questions/open/unrelated.md" not in output
