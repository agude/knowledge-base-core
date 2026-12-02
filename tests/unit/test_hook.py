"""In-process tests for the pre-commit hook: staging checks, validation, and stamping."""

import os
import shutil
import stat
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from kb import lint, publish, snapshot
from kb.commands import hook
from kb.context import Context
from kb.errors import KbError

TODAY = "2026-10-26"
NOW = {"KB_NOW": "2026-10-26T12:00:00Z"}
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Hook Test",
    "GIT_AUTHOR_EMAIL": "hook@example.invalid",
    "GIT_COMMITTER_NAME": "Hook Test",
    "GIT_COMMITTER_EMAIL": "hook@example.invalid",
}
ARTICLE = "---\ntitle: Backups\nupdated: 2026-10-20\n---\n# Backups\n\n## 1. Schedule\n\nNightly.\n"


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout


def repo(root: Path, files: dict[str, bytes]) -> Path:
    """A repository whose first commit holds the given files."""
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    for relpath, data in files.items():
        path = root / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", "Seed")
    return root


def stage_text(root: Path, relpath: str, text: str) -> None:
    (root / relpath).parent.mkdir(parents=True, exist_ok=True)
    (root / relpath).write_text(text, encoding="utf-8")
    git(root, "add", "--", relpath)


def test_a_commit_without_knowledge_changes_exits_silently(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    stage_text(root, "notes.txt", "note\n")

    assert hook.pre_commit(root, NOW) == 0
    assert capsys.readouterr().err == ""


def test_pending_to_archived_move_skips_publication_snapshot_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending = "observations/pending/item.md"
    archived = "observations/archived/item.md"
    root = repo(tmp_path / "content", {pending: b"Observation.\n"})
    (root / archived).parent.mkdir(parents=True)
    (root / pending).rename(root / archived)
    git(root, "add", "--all")

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("pending-to-archived move loaded publication blobs")

    monkeypatch.setattr(snapshot, "read_index", unexpected)

    assert hook.pre_commit(root, NOW) == 0


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        pytest.param(None, 1, id="unresolved-removal"),
        pytest.param("questions/resolved/", 0, id="resolve"),
    ],
)
def test_question_removals_use_references_without_running_corpus_lint_or_orphans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement: str | None, expected: int
) -> None:
    question = "questions/open/question.md"
    root = repo(
        tmp_path / "content",
        {
            "knowledge/a.md": (ARTICLE + f"\n[Question](../{question})\n").encode(),
            question: b"Question.\n",
        },
    )
    (root / question).unlink()
    if replacement is not None:
        (root / replacement).mkdir()
        (root / replacement / "question.md").write_text("Resolution.\n", encoding="utf-8")
    git(root, "add", "--all")

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("question-only change ran full validation")

    monkeypatch.setattr(lint, "check_document", unexpected)
    monkeypatch.setattr(lint, "orphan_findings", unexpected)
    monkeypatch.setattr(publish, "LinkIndex", unexpected)

    assert hook.pre_commit(root, NOW) == expected


def test_adding_a_question_validates_its_context_in_the_staged_snapshot(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    (root / "questions/open").mkdir(parents=True)
    stage_text(
        root,
        "questions/open/question.md",
        "---\ntitle: Question\ncontext: knowledge/a.md\n---\n\nWhy?\n",
    )

    assert hook.pre_commit(root, NOW) == 0
    assert capsys.readouterr().err == ""


def test_adding_a_question_reads_only_its_question_and_context_symlink_blobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    question_path = "questions/open/question.md"
    question_text = (
        "---\ntitle: Question\ncontext: knowledge/alias.md\n---\n\nThe question context is valid.\n"
    )
    root = repo(
        tmp_path / "content",
        {
            "knowledge/a.md": ARTICLE.encode(),
            "knowledge/unrelated.md": ARTICLE.replace("Backups", "Unrelated").encode(),
            "questions/open/existing.md": question_text.replace("Question", "Existing").encode(),
        },
    )
    alias = root / "knowledge/alias.md"
    alias.symlink_to("unrelated.md")
    git(root, "add", "knowledge/alias.md")
    git(root, "commit", "-q", "-m", "Add the context symlink")
    stage_text(root, question_path, question_text)
    original_index = snapshot.read_index
    original_head = snapshot.read_head
    original_blob = snapshot.GitFiles._blob
    blob_paths: list[str] = []

    def require_lazy_index(path: Path, *, lazy: bool = False) -> snapshot.GitFiles:
        assert lazy
        return original_index(path, lazy=lazy)

    def require_lazy_head(path: Path, command: str, *, lazy: bool = False) -> snapshot.GitFiles:
        assert lazy
        return original_head(path, command, lazy=lazy)

    def guarded_blob(content: snapshot.GitFiles, path: str, contents: bytes) -> bytes:
        blob_paths.append(path)
        assert path in {question_path, "knowledge/alias.md"}
        return original_blob(content, path, contents)

    def forbidden_reference_pass(*args: object, **kwargs: object) -> list[lint.Finding]:
        pytest.fail("a question-only hook ran the full Markdown reference pass")

    monkeypatch.setattr(snapshot, "read_index", require_lazy_index)
    monkeypatch.setattr(snapshot, "read_head", require_lazy_head)
    monkeypatch.setattr(snapshot.GitFiles, "_blob", guarded_blob)
    monkeypatch.setattr(lint, "reference_findings", forbidden_reference_pass)

    assert hook.pre_commit(root, NOW) == 0
    assert set(blob_paths) == {question_path, "knowledge/alias.md"}


def test_resolving_a_question_does_not_search_the_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    question_text = "---\ntitle: Question\ncontext: knowledge/a.md\n---\n\nWhy?\n"
    root = repo(
        tmp_path / "content",
        {
            "knowledge/a.md": ARTICLE.encode(),
            "questions/open/question.md": question_text.encode(),
        },
    )
    (root / "questions" / "resolved").mkdir()
    git(root, "mv", "questions/open/question.md", "questions/resolved/question.md")

    def forbidden_search(*args: object, **kwargs: object) -> list[str]:
        pytest.fail("resolving a question searched the content for references")

    monkeypatch.setattr(snapshot.GitFiles, "matching_markdown", forbidden_search)

    assert hook.pre_commit(root, NOW) == 0


def test_question_only_commit_rejects_a_missing_context(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    stage_text(
        root,
        "questions/open/question.md",
        "---\ntitle: Question\ncontext: knowledge/missing.md\n---\n\nWhy?\n",
    )

    assert hook.pre_commit(root, NOW) == 1
    assert "question context does not resolve: knowledge/missing.md" in capsys.readouterr().err


def test_question_only_commit_rejects_a_missing_conflict_claim_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = repo(
        tmp_path / "content",
        {
            "knowledge/a.md": ARTICLE.encode(),
            "sources/evidence.md": b"# Evidence\n",
        },
    )
    stage_text(
        root,
        "questions/open/conflict.md",
        "---\ntitle: Conflict\ncontext: knowledge/a.md\nkind: conflict\n"
        "target: knowledge/a.md#1-schedule\nclaims:\n"
        '  - {"text": "First", "source": "sources/missing.md"}\n'
        '  - {"text": "Second", "source": "sources/evidence.md"}\n'
        "---\n\nThe source records disagree.\n",
    )

    assert hook.pre_commit(root, NOW) == 1
    assert (
        "V6: conflict claim source does not resolve: sources/missing.md" in capsys.readouterr().err
    )


def test_question_validation_includes_existing_questions_when_another_path_vanishes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = "knowledge/gone.md"
    existing = "questions/open/existing.md"
    root = repo(
        tmp_path / "content",
        {
            "knowledge/a.md": ARTICLE.encode(),
            target: b"# Gone\n\n## Detail\n\nOld fact.\n",
            existing: (
                b"---\ntitle: Conflict\ncontext: knowledge/a.md\nkind: conflict\n"
                b"target: knowledge/gone.md#detail\nclaims:\n"
                b'  - {"text": "First", "source": "Alex, 2026-10-20"}\n'
                b'  - {"text": "Second", "source": "Alex, 2026-10-21"}\n'
                b"---\n\nThe records disagree.\n"
            ),
        },
    )
    (root / target).unlink()
    git(root, "add", "--all")
    stage_text(
        root,
        "questions/open/new.md",
        "---\ntitle: New question\ncontext: knowledge/a.md\n---\n\nWhy?\n",
    )

    assert hook.pre_commit(root, NOW) == 1
    assert "questions/open/existing.md" in capsys.readouterr().err


def test_question_only_commit_rejects_conflict_when_its_pending_copy_vanishes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pending = "observations/pending/X.md"
    question = "questions/open/conflict.md"
    root = repo(
        tmp_path / "content",
        {
            "knowledge/a.md": ARTICLE.encode(),
            pending: b"# Observation\n\n## Detail\n\nPending evidence.\n",
            question: (
                b"---\ntitle: Conflict\ncontext: knowledge/a.md\nkind: conflict\n"
                b"target: knowledge/a.md#1-schedule\nclaims:\n"
                b'  - {"text": "First", "source": "observations/archived/X.md#detail"}\n'
                b'  - {"text": "Second", "source": "Alex, 2026-10-20"}\n'
                b"---\n\nThe records disagree.\n"
            ),
        },
    )
    (root / pending).unlink()
    git(root, "add", "--all")

    assert hook.pre_commit(root, NOW) == 1
    err = capsys.readouterr().err
    assert question in err
    assert "conflict claim source does not resolve: observations/archived/X.md#detail" in err


def test_a_blocking_finding_rejects_the_commit_and_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    broken = ARTICLE + "\n# Second title\n"
    stage_text(root, "knowledge/a.md", broken)
    staged = git(root, "diff", "--cached", "--name-only")

    assert hook.pre_commit(root, NOW) == 1

    err = capsys.readouterr().err
    assert "hook: knowledge/a.md:" in err
    assert "second H1" in err
    assert "lint errors; commit rejected, nothing modified." in err
    assert (root / "knowledge/a.md").read_text(encoding="utf-8") == broken
    assert git(root, "diff", "--cached", "--name-only") == staged


def test_a_partially_staged_article_is_refused_without_changes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    stage_text(root, "knowledge/a.md", ARTICLE.replace("Nightly.", "Staged."))
    worktree = ARTICLE.replace("Nightly.", "Worktree.")
    (root / "knowledge/a.md").write_text(worktree, encoding="utf-8")

    assert hook.pre_commit(root, NOW) == 1

    assert (
        "hook: knowledge/a.md has unstaged changes; stage or discard the unstaged changes"
        in capsys.readouterr().err
    )
    assert (root / "knowledge/a.md").read_text(encoding="utf-8") == worktree


def test_a_staged_article_is_stamped_and_restaged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    stage_text(root, "knowledge/a.md", ARTICLE.replace("Nightly.", "Nightly and weekly."))

    assert hook.pre_commit(root, NOW) == 0

    text = (root / "knowledge/a.md").read_text(encoding="utf-8")
    assert text == ARTICLE.replace("Nightly.", "Nightly and weekly.").replace(
        "updated: 2026-10-20", f"updated: {TODAY}"
    )
    assert git(root, "show", ":knowledge/a.md") == text
    assert f"hook: stamped updated: {TODAY} on 1 article(s)" in capsys.readouterr().err


def test_a_partial_commit_is_validated_but_keeps_its_older_updated_value(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    edited = ARTICLE.replace("Nightly.", "Nightly and weekly.")
    stage_text(root, "knowledge/a.md", edited)
    temporary_index = root / ".git" / "kb-partial-index"
    shutil.copyfile(root / ".git" / "index", temporary_index)
    monkeypatch.setenv("GIT_INDEX_FILE", str(temporary_index))

    assert hook.pre_commit(root, {**NOW, "GIT_INDEX_FILE": str(temporary_index)}) == 0

    assert (root / "knowledge/a.md").read_text(encoding="utf-8") == edited
    assert (
        f"hook: knowledge/a.md has updated: 2026-10-20, not {TODAY} "
        "(partial commit; not stamping)" in capsys.readouterr().err
    )


def test_a_temporary_index_at_the_normal_path_is_not_partial(tmp_path: Path) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})

    assert hook._is_partial(root, {"GIT_INDEX_FILE": str(root / ".git" / "index")}) is False


def test_partial_detection_reads_the_supplied_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    monkeypatch.setenv("GIT_INDEX_FILE", str(root / ".git" / "next-index-1.lock"))

    assert hook._is_partial(root, {}) is False
    assert hook._is_partial(root, {"GIT_INDEX_FILE": str(root / ".git" / "next-index-1.lock")})


def test_a_symbolic_link_article_keeps_its_link_and_the_target_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = repo(tmp_path / "content", {"knowledge/real.md": ARTICLE.encode()})
    target = root / "knowledge/real.md"
    target.chmod(0o640)
    link = root / "knowledge/alias.md"
    link.symlink_to("real.md")
    git(root, "add", "--", "knowledge/alias.md")

    assert hook.pre_commit(root, NOW) == 0

    assert link.is_symlink()
    if sys.platform != "win32":  # Windows has no POSIX file modes
        assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert f"updated: {TODAY}" in target.read_text(encoding="utf-8")


def test_non_ascii_names_byte_order_marks_and_crlf_survive_stamping(
    tmp_path: Path,
) -> None:
    original = ("﻿" + ARTICLE.replace("\n", "\r\n")).encode("utf-8")
    root = repo(tmp_path / "content", {"knowledge/café.md": original})
    edited = original.replace(b"Nightly.", b"Weekly.")
    (root / "knowledge/café.md").write_bytes(edited)
    git(root, "add", "--", "knowledge/café.md")

    assert hook.pre_commit(root, NOW) == 0

    expected = edited.replace(b"updated: 2026-10-20", f"updated: {TODAY}".encode())
    assert (root / "knowledge/café.md").read_bytes() == expected


def test_preexisting_warnings_are_summarized_and_reference_errors_are_listed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy = ARTICLE.replace("\n---\n# Backups", "\nttl: 0\n---\n# Backups")
    old = ARTICLE.replace("Backups", "Old page") + "\n# Second H1\n\n[Broken](missing.md)\n"
    root = repo(
        tmp_path / "content",
        {
            "knowledge/old.md": old.encode(),
            "knowledge/a.md": ARTICLE.encode(),
            **{
                f"knowledge/legacy-{index}.md": legacy.replace(
                    "Backups", f"Legacy {index}"
                ).encode()
                for index in range(6)
            },
        },
    )
    stage_text(root, "knowledge/a.md", legacy.replace("Nightly.", "Weekly."))

    assert hook.pre_commit(root, NOW) == 0

    err = capsys.readouterr().err
    assert "hook:   knowledge/old.md:" in err
    assert "knowledge/old.md:" in err and "link target: missing.md" in err
    assert "second H1" not in err
    assert "knowledge/a.md:4: warning: deprecated: front matter ttl" in err
    assert (
        "Preexisting findings in unchanged articles: 14 (run kb lint --verbose for details)" in err
    )
    assert [line for line in err.splitlines() if ": warning: V3:" in line] == [
        "hook: knowledge/a.md:1: warning: V3: orphan page has no inbound links from other knowledge pages"
    ]
    assert len(err.splitlines()) == 5


def test_unclosed_marker_and_broken_link_are_both_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = "knowledge/a.md"
    root = repo(tmp_path / "content", {path: ARTICLE.encode()})
    edited = ARTICLE + "<!-- kb-section: status=current\n[Broken](missing.md)\n"
    stage_text(root, path, edited)

    assert hook.pre_commit(root, NOW) == 1

    err = capsys.readouterr().err
    assert f"{path}:10: error: section metadata comment is unclosed" in err
    assert f"{path}:11: error: missing local Markdown link target: missing.md" in err
    assert (root / path).read_text(encoding="utf-8") == edited


def test_deleting_an_article_that_an_unchanged_article_cites_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    index = (
        "---\ntitle: Index\nupdated: 2026-10-20\n---\n"
        "# Index\n\n## 1. Map\n\nSee [backups](backups.md).\n"
    )
    root = repo(
        tmp_path / "content",
        {"knowledge/index.md": index.encode(), "knowledge/backups.md": ARTICLE.encode()},
    )
    git(root, "rm", "-q", "--", "knowledge/backups.md")

    assert hook.pre_commit(root, NOW) == 1

    err = capsys.readouterr().err
    assert "hook: knowledge/index.md:" in err
    assert "missing local Markdown link target: backups.md" in err


def test_a_duplicated_updated_field_cannot_be_stamped_and_is_refused(tmp_path: Path) -> None:
    duplicated = (
        "---\ntitle: T\nupdated: 2026-10-20\nupdated: 2026-10-21\n---\n# T\n\n## 1. A\n\nText.\n"
    )
    root = repo(tmp_path / "content", {"knowledge/seed.md": ARTICLE.encode()})
    stage_text(root, "knowledge/dup.md", duplicated)

    with pytest.raises(KbError, match=r"hook: cannot stamp knowledge/dup\.md"):
        hook.pre_commit(root, NOW)


def test_outside_a_repository_the_staged_changes_cannot_be_read(tmp_path: Path) -> None:
    with pytest.raises(KbError, match="hook: cannot read the staged changes"):
        hook.pre_commit(tmp_path, NOW)


def test_run_reports_usage_help_and_filesystem_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert hook.run(["--help"]) == 0
    assert "Usage: kb hook pre-commit" in capsys.readouterr().out
    with pytest.raises(KbError, match="Usage: kb hook pre-commit"):
        hook.run(["post-commit"])
    with pytest.raises(KbError, match="Usage: kb hook pre-commit"):
        hook.run(["pre-commit", "extra"])

    def unreadable(*_args: object) -> int:
        raise OSError("disk unavailable")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(hook, "load", lambda *_args: Context(tmp_path, date(2026, 10, 26)))
    monkeypatch.setattr(hook, "pre_commit", unreadable)
    with pytest.raises(KbError, match="hook: disk unavailable"):
        hook.run(["pre-commit"])


@pytest.mark.parametrize("target_state", ["untracked", "unstaged-anchor"])
def test_references_must_resolve_in_the_index(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], target_state: str
) -> None:
    target_text = ARTICLE.replace("Backups", "Target")
    files = {"knowledge/a.md": ARTICLE.encode()}
    if target_state == "unstaged-anchor":
        files["knowledge/target.md"] = target_text.encode()
    root = repo(tmp_path / "content", files)
    target = root / "knowledge/target.md"
    target.write_text(target_text + "\n## 2. Only in worktree\n", encoding="utf-8")
    source = ARTICLE + "\nSee [target](target.md#2-only-in-worktree).\n"
    stage_text(root, "knowledge/a.md", source)
    before = git(root, "write-tree")

    assert hook.pre_commit(root, NOW) == 1

    assert "missing" in capsys.readouterr().err
    assert git(root, "write-tree") == before
    assert (root / "knowledge/a.md").read_text(encoding="utf-8") == source
    assert target.read_text(encoding="utf-8") == target_text + "\n## 2. Only in worktree\n"


def test_external_article_symlinks_are_refused_without_writing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    outside = tmp_path / "external.md"
    outside.write_text(ARTICLE, encoding="utf-8")
    link = root / "knowledge/alias.md"
    link.symlink_to(outside)
    git(root, "add", "--", "knowledge/alias.md")
    before = git(root, "write-tree")

    assert hook.pre_commit(root, NOW) == 1

    assert "outside" in capsys.readouterr().err
    assert outside.read_text(encoding="utf-8") == ARTICLE
    assert link.is_symlink()
    assert git(root, "write-tree") == before


def test_internal_link_with_unstaged_target_is_refused(tmp_path: Path) -> None:
    root = repo(tmp_path / "content", {"knowledge/real.md": ARTICLE.encode()})
    link = root / "knowledge/alias.md"
    link.symlink_to("real.md")
    git(root, "add", "--", "knowledge/alias.md")
    target = root / "knowledge/real.md"
    edited = ARTICLE.replace("Nightly.", "Unstaged edit.")
    target.write_text(edited, encoding="utf-8")
    before = git(root, "write-tree")

    assert hook.pre_commit(root, NOW) == 1

    assert target.read_text(encoding="utf-8") == edited
    assert git(root, "write-tree") == before
    assert link.is_symlink()


def test_an_internal_link_stamps_only_the_worktree_target_outside_the_change_set(
    tmp_path: Path,
) -> None:
    root = repo(tmp_path / "content", {"knowledge/real.md": ARTICLE.encode()})
    link = root / "knowledge/alias.md"
    link.symlink_to("real.md")
    git(root, "add", "--", "knowledge/alias.md")

    assert hook.pre_commit(root, NOW) == 0

    assert git(root, "show", ":knowledge/real.md") == ARTICLE
    assert git(root, "show", ":knowledge/alias.md") == "real.md"
    assert git(root, "diff", "--cached", "--name-only") == "knowledge/alias.md\n"
    assert git(root, "diff", "--name-only") == "knowledge/real.md\n"
    assert (root / "knowledge/real.md").read_text(encoding="utf-8") == ARTICLE.replace(
        "updated: 2026-10-20", f"updated: {TODAY}"
    )


@pytest.mark.parametrize("target_state", ["head", "staged"])
def test_references_to_indexed_targets_pass(tmp_path: Path, target_state: str) -> None:
    target_text = ARTICLE.replace("Backups", "Target")
    root = repo(
        tmp_path / "content",
        {"knowledge/a.md": ARTICLE.encode(), "knowledge/target.md": target_text.encode()},
    )
    fragment = "1-schedule"
    if target_state == "staged":
        fragment = "2-new-section"
        stage_text(root, "knowledge/target.md", target_text + "\n## 2. New section\n")
    stage_text(root, "knowledge/a.md", ARTICLE + f"\nSee [target](target.md#{fragment}).\n")

    assert hook.pre_commit(root, NOW) == 0


def test_internal_link_and_its_staged_target_are_both_preserved(tmp_path: Path) -> None:
    root = repo(tmp_path / "content", {"knowledge/real.md": ARTICLE.encode()})
    link = root / "knowledge/alias.md"
    link.symlink_to("real.md")
    stage_text(root, "knowledge/real.md", ARTICLE.replace("Nightly.", "Weekly."))
    git(root, "add", "--", "knowledge/alias.md")

    assert hook.pre_commit(root, NOW) == 0

    assert link.is_symlink()
    assert git(root, "show", ":knowledge/alias.md") == "real.md"
    expected = ARTICLE.replace("Nightly.", "Weekly.").replace(
        "updated: 2026-10-20", f"updated: {TODAY}"
    )
    assert git(root, "show", ":knowledge/real.md") == expected
    assert git(root, "diff", "--name-only") == ""


def test_stamping_preserves_worktree_crlf_when_git_normalizes_the_index(tmp_path: Path) -> None:
    root = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode()})
    git(root, "config", "core.autocrlf", "true")
    path = root / "knowledge/a.md"
    edited = ARTICLE.replace("Nightly.", "Weekly.").replace("\n", "\r\n")
    path.write_bytes(edited.encode())
    git(root, "add", "--", "knowledge/a.md")
    assert git(root, "diff", "--name-only") == ""

    assert hook.pre_commit(root, NOW) == 0

    expected = edited.replace("updated: 2026-10-20", f"updated: {TODAY}")
    assert path.read_bytes() == expected.encode()
    assert git(root, "show", ":knowledge/a.md") == expected.replace("\r\n", "\n")
    assert git(root, "diff", "--name-only") == ""


def test_section_removal_blocks_an_unchanged_incoming_reference(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = ARTICLE.replace("Backups", "Index") + "\nSee [b](b.md#2-second).\n"
    root = repo(
        tmp_path / "content",
        {
            "knowledge/a.md": source.encode(),
            "knowledge/b.md": (ARTICLE + "\n## 2. Second\n").encode(),
        },
    )
    stage_text(root, "knowledge/b.md", ARTICLE)
    before = git(root, "write-tree")

    assert hook.pre_commit(root, NOW) == 1

    assert "missing local Markdown link anchor '#2-second'" in capsys.readouterr().err
    assert git(root, "write-tree") == before
    assert (root / "knowledge/a.md").read_text(encoding="utf-8") == source
    assert (root / "knowledge/b.md").read_text(encoding="utf-8") == ARTICLE


def test_an_invalid_incoming_reference_is_not_newly_broken_by_target_removal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = ARTICLE + "\nSee [b](b.md#absent).\n"
    root = repo(
        tmp_path / "content",
        {"knowledge/a.md": source.encode(), "knowledge/b.md": ARTICLE.encode()},
    )
    git(root, "rm", "-q", "--", "knowledge/b.md")
    before = git(root, "write-tree")

    assert hook.pre_commit(root, NOW) == 0

    err = capsys.readouterr().err
    assert "missing local Markdown link target: b.md#absent" in err
    assert "Preexisting (not blocking)" not in err
    assert git(root, "write-tree") == before


def test_renaming_a_target_refuses_the_unchanged_incoming_reference(tmp_path: Path) -> None:
    source = ARTICLE.replace("Backups", "Index") + "\nSee [b](b.md#1-schedule).\n"
    root = repo(
        tmp_path / "content",
        {"knowledge/a.md": source.encode(), "knowledge/b.md": ARTICLE.encode()},
    )
    git(root, "mv", "knowledge/b.md", "knowledge/renamed.md")
    before = git(root, "write-tree")

    assert hook.pre_commit(root, NOW) == 1

    assert git(root, "write-tree") == before
    assert (root / "knowledge/renamed.md").read_text(encoding="utf-8") == ARTICLE
    assert (root / "knowledge/a.md").read_text(encoding="utf-8") == source


@pytest.mark.parametrize("mode", ["100644", "100755", "160000"])
def test_hook_checks_actual_index_modes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    original = b"---\ntitle: Source\ndate: 2026-10-01\norigin: Notes\nsynced: 2026-10-26\n---\n"
    path = "sources/old.md"
    replacement = "sources/next.md"
    root = repo(tmp_path / "content", {path: original, replacement: original})
    head = git(root, "rev-parse", "HEAD").strip()
    if mode == "160000":
        git(root, "update-index", "--add", "--cacheinfo", f"{mode},{head},sources/submodule.md")
    else:
        updated = original.replace(b"---\n", f"---\nsuperseded_by: {replacement}\n".encode(), 1)
        stage_text(root, path, updated.decode())
        if mode == "100755":
            git(root, "update-index", "--chmod=+x", "--", path)

    assert hook.pre_commit(root, NOW) == int(mode != "100644")
    if mode == "160000":
        assert "must be regular files" in capsys.readouterr().err
    if mode == "100755":
        assert "allow only adding superseded_by" in capsys.readouterr().err
