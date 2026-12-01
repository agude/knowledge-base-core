"""End-to-end tests for `kb edit`: section text from stdin placed in an article."""

from pathlib import Path

from .harness import Kb, link_fixture_pages

ARTICLE = (
    "---\ntitle: Workflow\nupdated: 2026-10-20\n---\n\n"
    "# Workflow\n\n## First\n\nFirst body.\n\n## Second\n\nSecond body.\n"
)


def _article(kb: Kb) -> Path:
    path = kb.content / "knowledge" / "workflow.md"
    path.write_text(ARTICLE, encoding="utf-8")
    return path


def test_help_lists_the_subcommands(git_kb: Kb) -> None:
    result = git_kb("edit", "--help")

    assert result.returncode == 0
    assert result.stdout.startswith(
        "Usage: kb edit {replace,append,insert,move,remove,supersede,meta,extract,merge} ...\n\n"
    )
    insert = git_kb("edit", "insert", "--help")
    assert insert.stdout.startswith(
        "Usage: kb edit insert ARTICLE (--after FRAGMENT | --before FRAGMENT)\n"
    )


def test_supersede_replaces_status_and_creates_cited_history_in_a_page_batch(
    git_kb: Kb,
) -> None:
    path = "knowledge/projects/solver.md"
    article = (
        "---\ntitle: Solver\nupdated: 2026-11-30\n---\n\n"
        "# Solver\n\n## Status\n\nThe solver uses algorithm v1.\n\n"
        "## Open items\n\nNone.\n\n"
        "## Decisions\n\n- 2026-11-20: Keep the current algorithm.[^decision]\n\n"
        "## Related\n\n- [Index](../index.md)\n\n"
        "[^decision]: Alex, 2026-11-20\n"
    )
    target = git_kb.content / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(article, encoding="utf-8")
    link_fixture_pages(git_kb)
    git_kb.git("add", "--", path, "knowledge/index.md")
    git_kb.git("commit", "-qm", "Add a fixture project page")
    before = git_kb.git("rev-parse", "HEAD")

    without_batch = git_kb(
        "edit",
        "supersede",
        f"{path}#1",
        "--text",
        "New solver uses algorithm v2.",
        "--history",
        "2026-12-01: The solver used algorithm v1.",
        "--cite",
        "old-solver=Alex, 2026-12-01",
    )
    assert without_batch.returncode == 1
    assert "start a batch" in without_batch.stderr
    assert target.read_text(encoding="utf-8") == article

    started = git_kb("curate", "start", "--pages", path)
    assert started.returncode == 0, started.stderr
    run = started.stdout.splitlines()[0].removeprefix("Created batch: ")
    edited = git_kb(
        "edit",
        "supersede",
        f"{path}#1",
        "--text",
        "-",
        "--history",
        "2026-12-01: The solver used algorithm v1.",
        "--cite",
        "old-solver=Alex, 2026-12-01",
        stdin="The solver uses algorithm v2.\n",
    )

    assert edited.returncode == 0, edited.stderr
    assert "History" in edited.stdout
    assert git_kb.git("rev-parse", "HEAD") == before

    first_edit = target.read_text(encoding="utf-8")
    for locator in (f"{path}#4", f"{path}#top"):
        refused = git_kb(
            "edit",
            "supersede",
            locator,
            "--text",
            "Attempted replacement.",
            "--history",
            "2026-12-03: Attempted change.",
            "--cite",
            "attempt=Alex, 2026-12-03",
        )
        assert refused.returncode == 1
        assert target.read_text(encoding="utf-8") == first_edit

    collision = git_kb(
        "edit",
        "supersede",
        f"{path}#1",
        "--text",
        "Attempted replacement.",
        "--history",
        "2026-12-03: Attempted change.",
        "--cite",
        "old-solver=Alex, 2026-12-03",
    )
    assert collision.returncode == 1
    assert "already has a different definition" in collision.stderr
    assert target.read_text(encoding="utf-8") == first_edit

    edited_again = git_kb(
        "edit",
        "supersede",
        f"{path}#1",
        "--text",
        "The solver uses algorithm v3.",
        "--history",
        "2026-12-02: The solver used algorithm v2.",
        "--cite",
        "older-solver=Alex, 2026-12-02",
    )
    assert edited_again.returncode == 0, edited_again.stderr
    changed = target.read_text(encoding="utf-8")
    assert "The solver uses algorithm v3." in changed
    assert (
        "## History\n"
        "\n- 2026-12-01: The solver used algorithm v1.[^old-solver]\n"
        "- 2026-12-02: The solver used algorithm v2.[^older-solver]\n"
    ) in changed
    assert changed.index("## History") < changed.index("## Related")
    assert "[^old-solver]: Alex, 2026-12-01" in changed
    assert "[^older-solver]: Alex, 2026-12-02" in changed
    assert "[^old-solver]: Alex, 2026-12-01\n[^older-solver]: Alex, 2026-12-02\n" in changed
    linted = git_kb("lint", path)
    assert linted.returncode == 0, linted.stdout + linted.stderr
    assert "Lint: 0 errors" in linted.stdout

    finished = git_kb("curate", "finish", run)
    assert finished.returncode == 0, finished.stderr
    assert git_kb.git("rev-parse", "HEAD") != before
    assert git_kb.git("status", "--porcelain") == ""


def test_insert_reports_the_new_locator_renumbering(git_kb: Kb) -> None:
    path = _article(git_kb)

    result = git_kb(
        "edit",
        "insert",
        "knowledge/workflow.md",
        "--after",
        "top",
        stdin="## Zeroth\n\nNew first section.\n",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "Edited: knowledge/workflow.md\n"
        "  knowledge/workflow.md#1 | Zeroth\n"
        "Renumbered: knowledge/workflow.md#1 -> #2 | First\n"
        "Renumbered: knowledge/workflow.md#2 -> #3 | Second\n"
    )
    assert "# Workflow\n\n## Zeroth\n\nNew first section.\n\n## First\n" in path.read_text(
        encoding="utf-8"
    )


def test_replace_append_move_and_remove(git_kb: Kb) -> None:
    path = _article(git_kb)

    replaced = git_kb(
        "edit", "replace", "knowledge/workflow.md#2", stdin="## Second\n\n- Rewritten entry.\n"
    )
    appended = git_kb("edit", "append", "knowledge/workflow.md#1", stdin="Appended paragraph.")
    moved = git_kb("edit", "move", "knowledge/workflow.md#2", "--before", "1")
    removed = git_kb("edit", "remove", "knowledge/workflow.md#2")

    for result in (replaced, appended, moved, removed):
        assert result.returncode == 0, result.stderr
    assert appended.stdout.startswith(
        "Edited: knowledge/workflow.md\n  knowledge/workflow.md#1 | First\n"
    )
    assert path.read_text(encoding="utf-8") == (
        "---\ntitle: Workflow\nupdated: 2026-10-20\n---\n\n"
        "# Workflow\n\n## Second\n\n- Rewritten entry.\n"
    )


def test_replace_and_append_top_edit_the_lead(git_kb: Kb) -> None:
    path = _article(git_kb)

    replaced = git_kb("edit", "replace", "knowledge/workflow.md#top", stdin="New lead.\n")
    appended = git_kb("edit", "append", "knowledge/workflow.md#top", stdin="More lead.")

    for result in (replaced, appended):
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith(
            "Edited: knowledge/workflow.md\n  knowledge/workflow.md#top | Workflow\n"
        )
    assert "# Workflow\n\nNew lead.\n\nMore lead.\n\n## First\n" in path.read_text(encoding="utf-8")


def test_replace_strips_markers_copied_from_read_and_preserves_fenced_examples(git_kb: Kb) -> None:
    path = _article(git_kb)
    path.write_text(
        ARTICLE.replace(
            "## First\n",
            "## First\n<!-- kb-section: status=current;\n  legacy=unknown -->\n",
        ).replace(
            "First body.\n",
            "First body.\n\n```markdown\n<!-- kb-section: example -->\n```\n\n"
            "### Child\n<!-- kb-section: status=current -->\nChild body.\n",
        ),
        encoding="utf-8",
    )
    locator = "knowledge/workflow.md#1"
    read = git_kb("read", locator)
    assert read.returncode == 0, read.stderr
    replacement = read.stdout.partition("\n")[2]
    assert "<!-- kb-section: status=current;" in replacement

    result = git_kb("edit", "replace", locator, stdin=replacement)

    assert result.returncode == 0, result.stderr
    edited = path.read_text(encoding="utf-8")
    assert edited.count("<!-- kb-section:") == 1
    assert "```markdown\n<!-- kb-section: example -->\n```" in edited
    assert "### Child\nChild body." in edited


def test_a_missing_section_lists_the_articles_sections_and_writes_nothing(git_kb: Kb) -> None:
    path = _article(git_kb)

    result = git_kb("edit", "replace", "knowledge/workflow.md#7", stdin="## Seventh\n\nText.")

    assert result.returncode == 1
    assert result.stderr == (
        "edit: no section 7. Its sections:\n"
        "  knowledge/workflow.md#1 | First\n"
        "  knowledge/workflow.md#2 | Second\n"
    )
    assert path.read_text(encoding="utf-8") == ARTICLE


def test_an_edit_that_adds_a_lint_error_is_refused(git_kb: Kb) -> None:
    path = _article(git_kb)

    result = git_kb("edit", "append", "knowledge/workflow.md#1", stdin="See [missing](missing.md).")

    assert result.returncode == 1
    assert "edit: the edit would add lint errors; nothing was written:" in result.stderr
    assert path.read_text(encoding="utf-8") == ARTICLE


def test_secret_text_is_refused_before_writing(git_kb: Kb) -> None:
    path = _article(git_kb)

    result = git_kb(
        "edit",
        "append",
        "knowledge/workflow.md#1",
        stdin='Notes.\npassword = "hunter2hunter2"\n',
    )

    assert result.returncode == 1
    assert result.stderr == (
        "edit: possible secret in the text on stdin (Secret Keyword) at line 2\n"
    )
    assert path.read_text(encoding="utf-8") == ARTICLE


def test_usage_errors(git_kb: Kb) -> None:
    _article(git_kb)

    no_fragment = git_kb("edit", "remove", "knowledge/workflow.md")
    no_top = git_kb("edit", "replace", "knowledge/workflow.md", stdin="Lead.")
    remove_top = git_kb("edit", "remove", "knowledge/workflow.md#top")
    both = git_kb("edit", "move", "knowledge/workflow.md#1", "--after", "2", "--before", "2")
    outside = git_kb("edit", "remove", "observations/pending/x.md#1")

    assert no_fragment.stderr == (
        "edit: remove needs a numbered section locator: ARTICLE#N or #N.M\n"
    )
    assert no_top.stderr == ("edit: replace needs a section locator: ARTICLE#N, #N.M, or #top\n")
    assert remove_top.stderr == (
        "edit: remove needs a numbered section locator: ARTICLE#N or #N.M\n"
    )
    assert both.stderr == ("Usage: kb edit move LOCATOR (--after FRAGMENT | --before FRAGMENT)\n")
    assert outside.returncode == 1
