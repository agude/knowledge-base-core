"""End-to-end tests for the content pre-commit hook, installed in fixture repositories.

The hook is a POSIX shell script that Git runs, so these tests run only where Git runs
it. Unit tests cover the same rules in process on every platform.
"""

import subprocess
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from kb import model

from .harness import Kb, link_fixture_pages, make_subdirectory_kb, run_git

TODAY = "2026-10-26"
ARTICLE = "---\ntitle: Backups\nupdated: 2026-10-20\n---\n# Backups\n\n## 1. Schedule\n\nNightly.\n"


def _install_hook(kb: Kb) -> Path:
    """Write the one-line hook that calls this interpreter's kb, as phase 4 setup will."""
    hooks = Path(
        run_git(
            kb.content,
            "rev-parse",
            "--path-format=absolute",
            "--git-path",
            "hooks",
        ).strip()
    )
    hook = hooks / "pre-commit"
    hooks.mkdir(parents=True, exist_ok=True)
    hook.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m kb hook pre-commit\n', encoding="utf-8")
    hook.chmod(0o755)
    return hook


def _commit(kb: Kb, message: str, *paths: str, amend: bool = False) -> CompletedProcess[str]:
    """Run git commit with the isolated environment, so the hook sees the fixed clock."""
    command = ["git", "commit", "-q", "-m", message]
    if amend:
        command.append("--amend")
    if paths:
        command.extend(["--", *paths])
    return subprocess.run(
        command,
        cwd=kb.content,
        env=kb.environment({}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )


def _write(kb: Kb, relative: str, text: str) -> Path:
    path = kb.content / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _committed(kb: Kb, relative: str) -> str:
    return run_git(kb.content, "show", f"HEAD:{relative}")


def test_a_commit_without_knowledge_changes_passes_silently(git_kb: Kb) -> None:
    _install_hook(git_kb)
    _write(git_kb, "notes.txt", "A note outside the knowledge base.\n")
    run_git(git_kb.content, "add", "--", "notes.txt")

    result = _commit(git_kb, "Add a note")

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_hook_rejects_staged_symlinks_before_stamping(git_kb: Kb) -> None:
    _install_hook(git_kb)
    target = _write(git_kb, "knowledge/real.md", ARTICLE)
    paths = ("knowledge/alias.md", "sources/.gitkeep", "questions/open/alias.md")
    for relative in paths:
        path = git_kb.content / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
    git_kb.git("add", "--", "knowledge/real.md", *paths)
    before = git_kb.git("write-tree")
    (git_kb.content / paths[0]).unlink()

    result = _commit(git_kb, "Add three symlinks and an article")

    assert result.returncode == 1
    for relative in paths:
        assert f"hook: {relative}:1: error: symlinks are not allowed in content" in result.stderr
    assert result.stderr.count(": error:") == len(paths)
    assert git_kb.git("write-tree") == before
    assert target.read_bytes() == ARTICLE.encode()


def test_v5_rejects_a_hand_commit_that_edits_an_existing_record_body(git_kb: Kb) -> None:
    _install_hook(git_kb)
    relpath = "sources/vendor-guide.md"
    original = _committed(git_kb, relpath)
    _write(git_kb, relpath, original.replace("Copied from", "Edited from"))
    run_git(git_kb.content, "add", "--", relpath)

    result = _commit(git_kb, "Edit an immutable source record")

    assert result.returncode == 1
    assert f"hook: {relpath}:1: error: V5:" in result.stderr
    assert "allow only adding superseded_by" in result.stderr


def test_v5_allows_adding_only_superseded_by_to_an_existing_record(git_kb: Kb) -> None:
    _install_hook(git_kb)
    relpath = "sources/vendor-guide.md"
    original = _committed(git_kb, relpath)
    updated = model.edit_front_matter(original, "superseded_by", "sources/new-record.md")
    _write(git_kb, relpath, updated)
    replacement = "sources/new-record.md"
    _write(
        git_kb,
        replacement,
        "---\ntitle: New\ndate: 2026-10-14\norigin: Notes\nsynced: 2026-10-26\n---\nBody.\n",
    )
    run_git(git_kb.content, "add", "--", relpath, replacement)

    result = _commit(git_kb, "Supersede an existing source record")

    assert result.returncode == 0, result.stderr
    assert _committed(git_kb, relpath) == updated


def test_a_commit_with_lint_warnings_succeeds_and_reports_them(git_kb: Kb) -> None:
    _install_hook(git_kb)
    relpath = "knowledge/infra/warnings.md"
    _write(
        git_kb, relpath, ARTICLE.replace("Backups", "Warnings") + "\n## 1. Schedule\n\nWeekly.\n"
    )
    run_git(git_kb.content, "add", "--", relpath)

    result = _commit(git_kb, "Add an article with a duplicate heading")

    assert result.returncode == 0, result.stderr
    assert f"hook: {relpath}:11: warning: duplicate H2 text: 1. Schedule\n" in result.stderr
    assert f"updated: {TODAY}" in _committed(git_kb, relpath)


def test_v8_blocks_an_undated_history_entry_on_a_migrated_page(git_kb: Kb) -> None:
    _install_hook(git_kb)
    relpath = "knowledge/infra/history.md"
    _write(
        git_kb,
        relpath,
        ARTICLE.replace("Backups", "History") + "\n## History\n\n- Previous schedule.\n",
    )
    git_kb.git("add", "--", relpath)

    result = _commit(git_kb, "Add an undated history entry")

    assert result.returncode == 1
    assert "V8: History list entry must start with a YYYY-MM-DD date" in result.stderr


def test_v8_keeps_a_legacy_page_exempt_from_history_entry_checks(git_kb: Kb) -> None:
    _install_hook(git_kb)
    relpath = "knowledge/infra/legacy-history.md"
    article = ARTICLE.replace("Backups", "Legacy history").replace(
        "updated: 2026-10-20", "updated: 2026-10-20\nttl: 30"
    )
    _write(
        git_kb,
        relpath,
        article + "\n## History\n\n- Previous schedule without a date.[^proof]\n\n"
        "[^proof]: Alex, 2026-10-20\n",
    )
    git_kb.git("add", "--", relpath)

    result = _commit(git_kb, "Add a legacy page with an undated history entry")

    assert result.returncode == 0, result.stderr
    assert "deprecated: front matter ttl" in result.stderr
    assert "V8: History list entry" not in result.stderr


def test_v8_ignores_nested_bullets_under_a_cited_history_entry(git_kb: Kb) -> None:
    _install_hook(git_kb)
    relpath = "knowledge/infra/nested-history.md"
    _write(
        git_kb,
        relpath,
        ARTICLE.replace("Backups", "Nested history")
        + "\n## History\n\n- 2026-10-01: Main entry.[^proof]\n"
        "  - Nested bullet without a date or citation.\n"
        "    1. Nested ordered item.\n\n"
        "[^proof]: Alex, 2026-10-01\n",
    )
    git_kb.git("add", "--", relpath)

    result = _commit(git_kb, "Add a cited history entry with nested items")

    assert result.returncode == 0, result.stderr
    assert "V8:" not in result.stderr


def test_hand_commit_with_a_template_placeholder_is_blocked(git_kb: Kb) -> None:
    _install_hook(git_kb)
    relpath = "knowledge/unfinished.md"
    _write(
        git_kb,
        relpath,
        ARTICLE.replace("Backups", "Draft").replace(
            "Nightly.", "**TODO: Replace this paragraph with the page lead.**"
        ),
    )
    git_kb.git("add", "--", relpath)
    before = git_kb.git("rev-parse", "HEAD")

    result = _commit(git_kb, "Add an unfinished draft")

    assert result.returncode == 1
    assert f"{relpath}:9: error: unfinished page template placeholder" in result.stderr
    assert git_kb.git("rev-parse", "HEAD") == before


def test_as_of_and_style_warnings_do_not_block_hand_edits(git_kb: Kb) -> None:
    _install_hook(git_kb)
    relpath = "knowledge/infra/dated.md"
    _write(
        git_kb,
        relpath,
        ARTICLE.replace("Backups", "Dated article")
        + "## Related\n## Review 2026-10-14\nStill open as of Nov 2026.\n",
    )
    run_git(git_kb.content, "add", "--", relpath)

    result = _commit(git_kb, "Add dated article")

    assert result.returncode == 0, result.stderr
    assert f"{relpath}:10: warning: Related must be the last H2" in result.stderr
    assert f"{relpath}:11: warning: H2 heading contains a date" in result.stderr
    assert f"{relpath}:12: warning: malformed as of date" in result.stderr
    assert f"updated: {TODAY}" in _committed(git_kb, relpath)


def test_hook_reads_staged_paths_from_a_configured_content_subdirectory(git_kb: Kb) -> None:
    nested = make_subdirectory_kb(git_kb)
    _install_hook(nested)
    broken = ARTICLE + "\n# Second title\n"
    path = nested.content / "knowledge/infra/hook-paths.md"
    path.write_text(broken, encoding="utf-8")
    run_git(nested.content, "add", "--", "knowledge/infra/hook-paths.md")
    head = run_git(nested.content, "rev-parse", "HEAD")

    result = _commit(nested, "Reject an invalid nested article")

    assert result.returncode == 1
    assert "hook: knowledge/infra/hook-paths.md:" in result.stderr
    assert run_git(nested.content, "rev-parse", "HEAD") == head
    assert path.read_text(encoding="utf-8") == broken


def test_hook_ignores_staged_articles_outside_the_configured_content_root(git_kb: Kb) -> None:
    nested = make_subdirectory_kb(git_kb)
    _install_hook(nested)
    outside = nested.content.parent / "knowledge/infra/outside-hook.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text(ARTICLE + "\n# Second title\n", encoding="utf-8")
    repository = Path(run_git(nested.content, "rev-parse", "--show-toplevel").strip())
    run_git(repository, "add", "--", "knowledge/infra/outside-hook.md")

    result = _commit(nested, "Commit an outside article")

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "outside-hook.md" in run_git(repository, "show", "--format=", "--name-only", "HEAD")


def test_an_invalid_article_is_rejected_and_nothing_is_changed(git_kb: Kb) -> None:
    _install_hook(git_kb)
    broken = ARTICLE + "\n# Second title\n"
    path = _write(git_kb, "knowledge/infra/backups.md", broken)
    run_git(git_kb.content, "add", "--", "knowledge/infra/backups.md")
    head = run_git(git_kb.content, "rev-parse", "HEAD")

    result = _commit(git_kb, "Break the backups article")

    assert result.returncode == 1
    assert "hook: knowledge/infra/backups.md:" in result.stderr
    assert "nothing modified" in result.stderr
    assert run_git(git_kb.content, "rev-parse", "HEAD") == head
    assert path.read_text(encoding="utf-8") == broken
    assert "knowledge/infra/backups.md" in run_git(
        git_kb.content, "diff", "--cached", "--name-only"
    )


def test_a_legacy_article_lints_with_warnings_and_commits_through_the_hook(git_kb: Kb) -> None:
    relpath = "knowledge/infra/backups.md"
    legacy = ARTICLE.replace(
        "updated: 2026-10-20\n",
        "updated: 2026-10-20\nverified: invalid\nttl: 0\nsources: missing.md\n",
    ).replace("## 1. Schedule\n", "## 1. Schedule\n<!-- kb-section: status=invalid; ttl=0 -->\n")
    _write(git_kb, relpath, legacy)
    link_fixture_pages(git_kb)
    linted = git_kb("lint", relpath)
    assert linted.returncode == 0, linted.stderr
    assert linted.stdout == (
        f"{relpath}:4: warning: deprecated: front matter verified\n"
        f"{relpath}:5: warning: deprecated: front matter ttl\n"
        f"{relpath}:6: warning: deprecated: front matter sources\n"
        f"{relpath}:11: warning: deprecated: section marker\n"
        "Lint: 0 errors, 4 warnings in 1 file(s)\n"
    )

    _install_hook(git_kb)
    run_git(git_kb.content, "add", "--", relpath)

    result = _commit(git_kb, "Describe the backup schedule")

    assert result.returncode == 0, result.stderr
    assert "deprecated: front matter verified" in result.stderr
    assert "deprecated: front matter ttl" in result.stderr
    assert "deprecated: front matter sources" in result.stderr
    assert "deprecated: section marker" in result.stderr
    assert f"hook: stamped updated: {TODAY} on 1 article(s)" in result.stderr
    assert _committed(git_kb, relpath) == legacy.replace("2026-10-20", TODAY)


def test_a_partially_staged_article_refuses_the_commit(git_kb: Kb) -> None:
    _install_hook(git_kb)
    _write(git_kb, "knowledge/infra/backups.md", ARTICLE.replace("Nightly.", "Staged."))
    run_git(git_kb.content, "add", "--", "knowledge/infra/backups.md")
    _write(git_kb, "knowledge/infra/backups.md", ARTICLE.replace("Nightly.", "Unstaged."))

    result = _commit(git_kb, "Commit a partly staged article")

    assert result.returncode == 1
    assert (
        "hook: knowledge/infra/backups.md has unstaged changes; "
        "stage or discard the unstaged changes" in result.stderr
    )
    assert "Unstaged." in (git_kb.content / "knowledge/infra/backups.md").read_text(
        encoding="utf-8"
    )


def test_a_path_limited_commit_is_partial_and_keeps_its_updated_value(git_kb: Kb) -> None:
    _install_hook(git_kb)
    edited = ARTICLE.replace("Nightly.", "Nightly and weekly.")
    _write(git_kb, "knowledge/infra/backups.md", edited)

    result = _commit(git_kb, "Commit one article by path", "knowledge/infra/backups.md")

    assert result.returncode == 0, result.stderr
    assert "not stamping" in result.stderr
    assert _committed(git_kb, "knowledge/infra/backups.md") == edited


def test_removing_an_article_that_another_article_cites_is_refused(git_kb: Kb) -> None:
    _write(
        git_kb,
        "knowledge/infra/index.md",
        "---\ntitle: Index\nupdated: 2026-10-20\n---\n"
        "# Index\n\n## 1. Map\n\nSee [backups](backups.md).\n",
    )
    run_git(git_kb.content, "add", "--all")
    run_git(git_kb.content, "commit", "-q", "-m", "Add an index")
    _install_hook(git_kb)
    run_git(git_kb.content, "rm", "-q", "--", "knowledge/infra/backups.md")

    result = _commit(git_kb, "Remove the backups article")

    assert result.returncode == 1
    assert "hook: knowledge/infra/index.md:" in result.stderr
    assert "missing local Markdown link target: backups.md" in result.stderr


def test_removing_an_archive_named_only_in_legacy_sources_is_allowed(git_kb: Kb) -> None:
    archived = "observations/archived/20261015T120000-b1c2d3e4.md"
    _write(git_kb, archived, "---\ntitle: Cited\ncreated: 2026-10-15\n---\n\n## 1. Note\n\nText.\n")
    _write(
        git_kb,
        "knowledge/infra/cited.md",
        "---\ntitle: Cited\nupdated: 2026-10-20\n"
        f"sources:\n  - {archived}\n---\n# Cited\n\n## 1. Fact\n\nText.\n",
    )
    run_git(git_kb.content, "add", "--all")
    run_git(git_kb.content, "commit", "-q", "-m", "Cite an archived observation")
    _install_hook(git_kb)
    run_git(git_kb.content, "rm", "-q", "--", archived)

    result = _commit(git_kb, "Remove the archived observation")

    assert result.returncode == 0, result.stderr


def test_preexisting_findings_are_reported_and_do_not_block(git_kb: Kb) -> None:
    _install_hook(git_kb)
    _write(git_kb, "knowledge/infra/new.md", ARTICLE.replace("Backups", "New note"))
    run_git(git_kb.content, "add", "--", "knowledge/infra/new.md")

    result = _commit(git_kb, "Add a clean article beside preexisting problems")

    assert result.returncode == 0, result.stderr
    assert "hook: Preexisting findings in unchanged articles:" in result.stderr


def test_hand_commit_rejects_an_alias_matching_an_unchanged_indexed_page(git_kb: Kb) -> None:
    _install_hook(git_kb)
    original = "knowledge/infra/backups.md"
    incoming = "knowledge/infra/new.md"
    _write(git_kb, original, ARTICLE.replace("Backups", "Unstaged name"))
    text = ARTICLE.replace("title: Backups", 'title: New page\naliases:\n  - "  BACKUPS  "')
    _write(git_kb, incoming, text)
    run_git(git_kb.content, "add", "--", incoming)
    head = run_git(git_kb.content, "rev-parse", "HEAD")

    result = _commit(git_kb, "Add a duplicate page alias")

    assert result.returncode == 1
    assert f"{incoming}:3: error: V4:" in result.stderr
    assert f"also used by {original}" in result.stderr
    assert run_git(git_kb.content, "rev-parse", "HEAD") == head
    assert (git_kb.content / incoming).read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    "command",
    [
        ["observe", "--title", "Hook observation", "--body", "The hook must not wait."],
        [
            "gap",
            "--title",
            "Hook gap",
            "--body",
            "The hook must not wait.",
            "--context",
            "infra",
        ],
    ],
)
def test_observe_and_gap_commits_run_the_hook_without_waiting_for_the_lock(
    git_kb: Kb, command: list[str]
) -> None:
    _install_hook(git_kb)

    result = git_kb(*command)

    assert result.returncode == 0, result.stderr
    assert "busy" not in result.stderr
    assert run_git(git_kb.content, "status", "--porcelain") == ""


@pytest.mark.parametrize("partial", [False, True])
def test_commit_references_use_the_effective_index(git_kb: Kb, partial: bool) -> None:
    _install_hook(git_kb)
    source_path = "knowledge/infra/index-only.md"
    source = (
        ARTICLE.replace("Backups", "Index") + "\nSee [target](untracked-target.md#1-schedule).\n"
    )
    _write(git_kb, source_path, source)
    target = _write(git_kb, "knowledge/infra/untracked-target.md", ARTICLE)
    run_git(git_kb.content, "add", "--", source_path)
    before = run_git(git_kb.content, "write-tree")
    head = run_git(git_kb.content, "rev-parse", "HEAD")

    result = _commit(git_kb, "Reject an absent indexed target", *([source_path] if partial else []))

    assert result.returncode == 1
    assert "missing local Markdown link target" in result.stderr
    assert run_git(git_kb.content, "rev-parse", "HEAD") == head
    assert run_git(git_kb.content, "write-tree") == before
    assert (git_kb.content / source_path).read_text(encoding="utf-8") == source
    assert target.read_text(encoding="utf-8") == ARTICLE


@pytest.mark.parametrize("fragment", ["1", "%30%31.1"])
def test_hand_edit_cannot_commit_a_numeric_markdown_fragment(git_kb: Kb, fragment: str) -> None:
    _install_hook(git_kb)
    path = "knowledge/infra/numbered-link.md"
    article = ARTICLE.replace("Backups", "Numbered link")
    _write(git_kb, path, f"{article}\n[Schedule](#{fragment})\n")
    run_git(git_kb.content, "add", "--", path)
    head = run_git(git_kb.content, "rev-parse", "HEAD")

    lint = git_kb("lint", path)
    result = _commit(git_kb, "Add a numeric fragment by hand")

    assert lint.returncode == result.returncode == 1
    assert "use a heading slug instead of a numeric link fragment" in lint.stdout
    assert "use a heading slug instead of a numeric link fragment" in result.stderr
    assert run_git(git_kb.content, "rev-parse", "HEAD") == head


def test_footnote_observation_must_resolve_in_the_staged_snapshot(git_kb: Kb) -> None:
    _install_hook(git_kb)
    observation = "observations/archived/20261015T120000-b1c2d3e4.md"
    _write(git_kb, observation, "# Observation\n\n## Schedule\n\nNightly.\n")
    relpath = "knowledge/infra/footnotes.md"
    _write(
        git_kb,
        relpath,
        ARTICLE.replace("Backups", "Citations").rstrip()
        + f"[^schedule]\n\n[^schedule]: `{observation}#schedule`.\n",
    )
    run_git(git_kb.content, "add", "--", relpath)

    invalid = _commit(git_kb, "Cite an unstaged observation")

    assert invalid.returncode == 1
    assert f"unresolved footnote observation: {observation}#schedule" in invalid.stderr

    run_git(git_kb.content, "add", "--", observation)
    valid = _commit(git_kb, "Cite a staged observation")
    assert valid.returncode == 0, valid.stderr
    assert f"updated: {TODAY}" in _committed(git_kb, relpath)


def test_hand_commit_reports_an_orphan_created_elsewhere_using_the_index(git_kb: Kb) -> None:
    kb = git_kb
    index = "knowledge/index.md"
    area_index = "knowledge/area/index.md"
    orphan = "knowledge/area/guide.md"
    nested_index = "knowledge/area/sub/index.md"
    cited = "knowledge/area/cited.md"
    _write(kb, index, ARTICLE.replace("Backups", "Wiki") + "\n[Guide](area/guide.md)\n")
    _write(kb, area_index, ARTICLE.replace("Backups", "Area") + "\n[^source]: [Cited](cited.md)\n")
    _write(kb, orphan, ARTICLE.replace("Backups", "Guide") + "\n[Self](#1-schedule)\n")
    _write(kb, nested_index, ARTICLE.replace("Backups", "Nested"))
    _write(kb, cited, ARTICLE.replace("Backups", "Cited"))
    kb.git("add", "--", index, area_index, orphan, nested_index, cited)
    kb.git("commit", "-qm", "Link the guide from the index")
    _install_hook(kb)

    _write(kb, index, ARTICLE.replace("Backups", "Wiki"))
    scoped = kb("lint", index, "--strict")
    assert "V3:" not in scoped.stdout
    linted = kb("lint")
    assert any(
        line.startswith("warnings: V3: orphan page has no inbound links from other knowledge pages")
        for line in linted.stdout.splitlines()
    )
    assert orphan not in linted.stdout
    detailed = kb("lint", "--verbose")
    assert f"{orphan}:1: warning: V3:" in detailed.stdout
    assert f"{nested_index}:1: warning: V3:" in detailed.stdout
    assert f"{area_index}:1: warning: V3:" not in detailed.stdout
    assert f"{cited}:1: warning: V3:" not in detailed.stdout
    kb.git("add", "--", index)

    # A worktree-only link on another page cannot give the guide an inbound staged link.
    _write(kb, area_index, ARTICLE.replace("Backups", "Area") + "\n[Guide](guide.md)\n")
    result = _commit(kb, "Remove the last staged link to the guide")
    assert result.returncode == 0, result.stderr
    assert f"{orphan}:1: warning: V3:" in result.stderr
    assert f"{nested_index}:1: warning: V3:" not in result.stderr
    assert f"{area_index}:1: warning: V3:" not in result.stderr


@pytest.mark.parametrize("answer", ["Solved.", "Details. " * 150])
def test_resolve_can_move_a_question_linked_from_an_article(git_kb: Kb, answer: str) -> None:
    question = "questions/open/20261001T090000-bbbb2222.md"
    page = "knowledge/infra/backups.md"
    _write(git_kb, page, _committed(git_kb, page) + f"\n[Question](../../{question})\n")
    git_kb.git("add", "--", page)
    git_kb.git("commit", "-qm", "Link to an open question")
    _install_hook(git_kb)

    result = git_kb("resolve", question, "--answer", answer, "--obsolete")

    assert result.returncode == 0, result.stderr
    assert not (git_kb.content / question).exists()
    assert (git_kb.content / question.replace("/open/", "/resolved/")).is_file()


@pytest.mark.parametrize("missing", ["title", "date", "origin", "synced"])
def test_the_hook_blocks_hand_added_records_with_missing_metadata(git_kb: Kb, missing: str) -> None:
    _install_hook(git_kb)
    path = "sources/incomplete.md"
    fields = {"title": "New", "date": "2026-10-01", "origin": "Notes", "synced": "2026-10-26"}
    text = "".join(f"{name}: {value}\n" for name, value in fields.items() if name != missing)
    _write(git_kb, path, f"---\n{text}---\n\nBody.\n")
    git_kb.git("add", "--", path)

    result = _commit(git_kb, "Add an incomplete record")

    assert result.returncode == 1
    assert f"V5: source record requires {missing}" in result.stderr


def test_soft_reset_lets_a_local_record_addition_be_corrected(git_kb: Kb) -> None:
    _install_hook(git_kb)
    path = "sources/local.md"
    text = "---\ntitle: Record\ndate: 2026-10-01\norigin: Notes\nsynced: 2026-10-26\n---\n\nOriginal.\n"
    parent = git_kb.git("rev-parse", "HEAD")
    _write(git_kb, path, text)
    git_kb.git("add", "--", path)
    assert _commit(git_kb, "Add a local record").returncode == 0
    _write(git_kb, path, text.replace("Original.", "Corrected."))
    git_kb.git("add", "--", path)

    amend = _commit(git_kb, "Correct the record", amend=True)

    assert amend.returncode == 1
    assert "allow only adding superseded_by" in amend.stderr
    git_kb.git("reset", "--soft", "HEAD~1")
    assert git_kb.git("rev-parse", "HEAD") == parent
    assert _commit(git_kb, "Add the corrected record").returncode == 0
    assert _committed(git_kb, path).endswith("Corrected.\n")


def test_hand_renaming_a_conflict_target_heading_fails_the_hook(git_kb: Kb) -> None:
    _install_hook(git_kb)
    question = "questions/open/schedule-conflict.md"
    text = (
        "---\n"
        "title: Backup schedule conflict\n"
        "context: knowledge/infra\n"
        "kind: conflict\n"
        'target: "knowledge/infra/backups.md#schedule"\n'
        "claims:\n"
        '  - {"text": "Sunday", "source": "sources/vendor-guide.md#1"}\n'
        '  - {"text": "Saturday", "source": '
        '"observations/archived/20260615T083000-9a8b7c6d.md"}\n'
        "---\n\n"
        "The sources disagree.\n"
    )
    _write(git_kb, question, text)
    git_kb.git("add", "--", question)
    added = _commit(git_kb, "Add an open conflict")
    assert added.returncode == 0, added.stderr

    article = "knowledge/infra/backups.md"
    original = _committed(git_kb, article)
    changed = original.replace("## Schedule", "## Backup timing")
    _write(git_kb, article, changed)
    git_kb.git("add", "--", article)

    result = _commit(git_kb, "Rename the disputed heading")

    assert result.returncode == 1
    assert "conflict target has no heading slug #schedule" in result.stderr
    assert _committed(git_kb, article) == original
    assert (git_kb.content / article).read_text(encoding="utf-8") == changed
