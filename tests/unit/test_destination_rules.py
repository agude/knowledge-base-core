"""Tests for the destination rules against real Git repositories."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kb import curation, destination_rules, snapshot
from kb.errors import KbError

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Destination Test",
    "GIT_AUTHOR_EMAIL": "destination@example.invalid",
    "GIT_COMMITTER_NAME": "Destination Test",
    "GIT_COMMITTER_EMAIL": "destination@example.invalid",
}


def git(root: Path, *words: str) -> str:
    result = subprocess.run(
        ["git", *words],
        cwd=root,
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout.strip()


def commit_articles(repository: Path, content: Path, *names: str) -> str:
    """Commit articles in a new repository and return the commit."""
    (content / "knowledge").mkdir(parents=True)
    for name in names:
        (content / "knowledge" / name).write_text(
            "# Article\n\n## Fact\n\nOld fact.\n", encoding="utf-8"
        )
    git(repository, "init", "-q", "-b", "main")
    git(repository, "add", "--all")
    git(repository, "commit", "-q", "-m", "Seed")
    return git(repository, "rev-parse", "HEAD")


@pytest.mark.parametrize("nested", [False, True], ids=["repository-root", "subdirectory"])
def test_only_the_named_article_counts_as_changed(tmp_path: Path, nested: bool) -> None:
    content = tmp_path / "content" if nested else tmp_path
    base = commit_articles(tmp_path, content, "a1.md", "a[1].md")
    (content / "knowledge" / "a1.md").write_text(
        "# Article\n\n## Fact\n\nNew fact.\n", encoding="utf-8"
    )
    (content / "knowledge" / "new.md").write_text("# New\n", encoding="utf-8")

    changed = {
        name: destination_rules._changed_since(content, base, f"knowledge/{name}")
        for name in ("a1.md", "a[1].md", "new.md")
    }

    assert changed == {"a1.md": True, "a[1].md": False, "new.md": True}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no executable bit")
def test_a_new_file_mode_is_not_a_changed_article(tmp_path: Path) -> None:
    base = commit_articles(tmp_path, tmp_path, "a1.md")
    (tmp_path / "knowledge" / "a1.md").chmod(0o755)
    assert "M knowledge/a1.md" in git(tmp_path, "status", "--porcelain")

    assert not destination_rules._changed_since(tmp_path, base, "knowledge/a1.md")


def test_an_article_stored_with_crlf_is_unchanged_under_autocrlf(tmp_path: Path) -> None:
    article = tmp_path / "knowledge" / "a1.md"
    article.parent.mkdir()
    article.write_bytes(b"# Article\r\n\r\nOld fact.\r\n")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "core.autocrlf", "false")
    git(tmp_path, "add", "--all")
    git(tmp_path, "commit", "-q", "-m", "Seed")
    base = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "config", "core.autocrlf", "true")

    assert not destination_rules._changed_since(tmp_path, base, "knowledge/a1.md")

    article.write_bytes(b"# Article\r\n\r\nNew fact.\r\n")
    assert destination_rules._changed_since(tmp_path, base, "knowledge/a1.md")


def test_an_unavailable_base_is_an_error_and_not_a_new_article(tmp_path: Path) -> None:
    commit_articles(tmp_path, tmp_path, "a1.md")

    with pytest.raises(KbError, match=r"cannot compare knowledge/a1\.md with the batch base: \S"):
        destination_rules._changed_since(tmp_path, "f" * 40, "knowledge/a1.md")


def completed_batch(base: str | None, disposition: curation.Disposition) -> curation.Batch:
    """A batch whose one member is complete with knowledge/a1.md as its destination."""
    now = datetime(2026, 10, 26, tzinfo=UTC)
    member = curation.finish_archive(
        curation.begin_archive(
            curation.make_member("one.md", b"Evidence.\n", 10),
            disposition,
            (curation.Destination("knowledge/a1.md#1", "Fact"),),
            None,
            "0" * 64,
        )
    )
    return curation.make_batch(
        "20261026T000000-00000000", now, 100, [member], synchronized=False, base_commit=base
    )


def test_publication_compares_the_proposed_tree_with_the_base(tmp_path: Path) -> None:
    base = commit_articles(tmp_path, tmp_path, "a1.md")
    unchanged = snapshot.read_index(tmp_path)
    # The worktree edit is not staged, so the proposed commit does not hold it.
    (tmp_path / "knowledge" / "a1.md").write_text(
        "# Article\n\n## Fact\n\nNew fact.\n", encoding="utf-8"
    )

    with pytest.raises(KbError, match=r"a1\.md is unchanged since the batch started"):
        destination_rules.require_published(
            tmp_path, completed_batch(base, "incorporated"), unchanged
        )
    destination_rules.require_published(tmp_path, completed_batch(base, "duplicate"), unchanged)
    destination_rules.require_published(tmp_path, completed_batch(None, "incorporated"), unchanged)

    git(tmp_path, "add", "--all")
    destination_rules.require_published(
        tmp_path, completed_batch(base, "incorporated"), snapshot.read_index(tmp_path)
    )


@pytest.mark.parametrize("base_recorded", [True, False])
def test_publication_needs_every_destination_in_the_proposed_tree(
    tmp_path: Path, base_recorded: bool
) -> None:
    commit = commit_articles(tmp_path, tmp_path, "other.md")
    batch = completed_batch(commit if base_recorded else None, "duplicate")

    with pytest.raises(KbError, match=r"a1\.md is a destination of one\.md, but the commit"):
        destination_rules.require_published(tmp_path, batch, snapshot.read_index(tmp_path))
