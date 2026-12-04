"""A failed move restores the pages and manifest it has already replaced."""

import errno
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kb import curation, locators, model, page_move, snapshot
from kb.errors import KbError


def test_move_rolls_back_if_removing_the_old_page_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "old.md"
    new = tmp_path / "new.md"
    linking = tmp_path / "linking.md"
    manifest = tmp_path / "batch.json"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    original = {old: b"old", linking: b"link to old", manifest: b"old scope"}
    for path, data in original.items():
        path.write_bytes(data)
    unlink = Path.unlink

    def refuse_old(path: Path, missing_ok: bool = False) -> None:
        if path == old:
            raise PermissionError("cannot remove old page")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse_old)
    edits = [
        page_move.Edit(old, new, b"moved"),
        page_move.Edit(linking, linking, b"link to new"),
        page_move.Edit(manifest, manifest, b"expanded scope"),
    ]

    with pytest.raises(PermissionError, match="cannot remove old page"):
        page_move._apply(scratch, edits, old)

    assert not new.exists()
    assert {path: path.read_bytes() for path in original} == original


def test_unwritable_questions_directory_rolls_back_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "knowledge/old.md"
    new = tmp_path / "knowledge/new/nested/new.md"
    linking = tmp_path / "knowledge/linking.md"
    question = tmp_path / "questions/open/question.md"
    manifest = tmp_path / "batch.json"
    git_directory = tmp_path / ".git"
    git_directory.mkdir()
    original = {old: b"old", linking: b"link to old", question: b"old context", manifest: b"scope"}
    for path, data in original.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    batch = curation.make_batch(
        "20261026T120000-a1b2c3d4",
        datetime(2026, 10, 26, 12, tzinfo=UTC),
        0,
        (),
        pages=("knowledge/old.md",),
    )
    replace = Path.replace

    def deny_question_write(path: Path, target: Path) -> Path:
        if target.parent == question.parent:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        return replace(path, target)

    page_edits = [page_move.Edit(old, new, b"moved"), page_move.Edit(linking, linking, b"updated")]
    question_edits = [page_move.Edit(question, question, b"new context")]

    question.parent.chmod(0o555)
    try:
        if os.access(question.parent, os.W_OK):
            monkeypatch.setattr(Path, "replace", deny_question_write)
        with pytest.raises(KbError, match=r"mv: .*Permission denied.*questions[/\\]open"):
            page_move.apply_batch(
                tmp_path,
                git_directory,
                batch,
                manifest,
                page_edits,
                "mv",
                removed="knowledge/old.md",
                created="knowledge/new/nested/new.md",
                questions=question_edits,
            )
    finally:
        question.parent.chmod(0o755)

    assert not (tmp_path / "knowledge/new").exists()
    assert {path: path.read_bytes() for path in original} == original


def test_move_rewrites_open_conflict_targets_and_contexts(tmp_path: Path) -> None:
    old = "knowledge/old.md"
    new = "knowledge/new.md"
    article = tmp_path / old
    article.parent.mkdir(parents=True)
    article.write_text("# Old\n\n## Status\n\nCurrent.\n", encoding="utf-8")
    question = tmp_path / "questions/open/conflict.md"
    question.parent.mkdir(parents=True)
    question.write_text(
        "---\ntitle: Disputed status\ncontext: knowledge/old.md\nkind: conflict\n"
        "target: knowledge/old.md#status\n---\n\nTwo sources disagree.\n",
        encoding="utf-8",
    )

    edits = page_move.question_edits(tmp_path, old, new, "mv")

    assert len(edits) == 1
    updated = edits[0].content.decode("utf-8")
    assert 'context: "knowledge/new.md"' in updated
    assert 'target: "knowledge/new.md#status"' in updated


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        pytest.param("knowledge/page.md#page", True, id="same-page"),
        pytest.param("knowledge/page-extra.md#page", False, id="prefix-neighbor"),
        pytest.param("knowledge/other.md#page", False, id="different-page"),
    ],
)
def test_question_targets_match_the_removed_page_by_path_boundary(
    tmp_path: Path, target: str, expected: bool
) -> None:
    page = tmp_path / "knowledge/page.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Page\n", encoding="utf-8")
    question_path = tmp_path / "questions/open/conflict.md"
    question_path.parent.mkdir(parents=True)
    question_path.write_text(f"---\nkind: conflict\ntarget: {target}\n---\n", encoding="utf-8")

    found = page_move.questions_with_target(tmp_path, "knowledge/page.md", "rm")

    assert ("questions/open/conflict.md" in found) is expected


def test_move_rewrites_a_conflict_target_for_a_renamed_h1(tmp_path: Path) -> None:
    old = "knowledge/old.md"
    new = "knowledge/new.md"
    article = tmp_path / old
    article.parent.mkdir(parents=True)
    article.write_text(
        "---\ntitle: Old title\n---\n\n# Old title\n\n## Status\nCurrent.\n",
        encoding="utf-8",
    )
    question_path = tmp_path / "questions/open/conflict.md"
    question_path.parent.mkdir(parents=True)
    question_path.write_text(
        "---\nkind: conflict\ntarget: knowledge/old.md#old-title\n---\n",
        encoding="utf-8",
    )
    document = model.parse(old, article.read_text(encoding="utf-8"))
    old_anchor = locators.heading_anchors(document)[document.h1_positions[0]]

    edits = page_move.question_edits(
        tmp_path,
        old,
        new,
        "mv",
        heading_target_mappings={old_anchor: "new-title"},
    )

    assert 'target: "knowledge/new.md#new-title"' in edits[0].content.decode("utf-8")


@pytest.mark.parametrize(
    ("headings", "expected"),
    [
        pytest.param(
            "# Foo\n\n## Foo\n",
            {"foo": "bar", "foo-1": "foo"},
            id="duplicate-h1-and-h2",
        ),
        pytest.param(
            "# Foo\n\n## Bar\n",
            {"foo": "bar", "bar": "bar-1"},
            id="new-h1-collides-with-following-heading",
        ),
        pytest.param(
            "# Foo\n\n```md\n## Bar\n```\n\n- Parent\n  - ## Bar\n\n"
            "| ## Bar |\n|---|\n\n## Bar\n\n## Unaffected e.g. NAS\n",
            {"foo": "bar", "bar": "bar-1"},
            id="code-nested-list-table-abbreviation-and-unaffected-anchor",
        ),
    ],
)
def test_heading_anchor_changes_follow_line_positions(
    headings: str, expected: dict[str, str]
) -> None:
    old_text = headings.replace("\n", "\r\n")
    before = model.parse("knowledge/a.md", old_text)
    after = model.parse("knowledge/a.md", old_text.replace("# Foo", "# Bar", 1))

    targets = page_move._heading_anchor_targets(before, after)
    assert all(targets[fragment] == anchor for fragment, anchor in expected.items())


def test_move_rewrites_numbered_and_raw_heading_links_to_the_github_slug(tmp_path: Path) -> None:
    old = "knowledge/old.md"
    new = "knowledge/new.md"
    text = (
        "# Old\n\n[Numbered](old.md#1) [Raw](old.md#First%20Section) "
        "[Slug](old.md#first-section)\n\n## First Section\n"
    )
    (tmp_path / old).parent.mkdir(parents=True)
    (tmp_path / old).write_text(text, encoding="utf-8")
    before = model.parse(old, text)
    after = model.parse(new, text)
    targets = page_move._heading_anchor_targets(before, after)

    rewritten = page_move._rewrite_links(
        snapshot.Worktree(tmp_path), before, text, old, new, targets
    )

    assert "[Numbered](new.md#first-section)" in rewritten
    assert "[Raw](new.md#first-section)" in rewritten
    assert "[Slug](new.md#first-section)" in rewritten
