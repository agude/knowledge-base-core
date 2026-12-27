"""End-to-end tests for `kb edit`: section text from stdin placed in an article."""

from pathlib import Path

from .harness import Kb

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
        "Usage: kb edit {replace,append,insert,move,remove,sub} ...\n\n"
    )
    insert = git_kb("edit", "insert", "--help")
    assert insert.stdout.startswith(
        "Usage: kb edit insert ARTICLE (--after FRAGMENT | --before FRAGMENT)\n"
    )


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


def test_sub_changes_one_literal_occurrence_and_reports_the_section(git_kb: Kb) -> None:
    path = _article(git_kb)

    result = git_kb(
        "edit",
        "sub",
        "knowledge/workflow.md#2",
        "--old",
        "Second body.",
        "--new",
        "- Second body,\n- now two bullets.",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Edited: knowledge/workflow.md\n  knowledge/workflow.md#2 | Second\n"
    assert path.read_text(encoding="utf-8") == ARTICLE.replace(
        "Second body.", "- Second body,\n- now two bullets."
    )


def test_sub_in_the_lead_reports_top(git_kb: Kb) -> None:
    path = _article(git_kb)
    path.write_text(ARTICLE.replace("# Workflow\n", "# Workflow\n\nThe lead.\n"), encoding="utf-8")

    result = git_kb("edit", "sub", "knowledge/workflow.md#top", "--old", "lead", "--new", "intro")

    assert result.returncode == 0, result.stderr
    assert (
        result.stdout == "Edited: knowledge/workflow.md\n  knowledge/workflow.md#top | Workflow\n"
    )
    assert "# Workflow\n\nThe intro.\n\n## First\n" in path.read_text(encoding="utf-8")


def test_sub_refusals_write_nothing(git_kb: Kb) -> None:
    path = _article(git_kb)
    original = ARTICLE.replace("First body.", "First body. First again.")
    path.write_text(original, encoding="utf-8")

    missing = git_kb("edit", "sub", "knowledge/workflow.md#1", "--old", "Second", "--new", "x")
    several = git_kb("edit", "sub", "knowledge/workflow.md#1", "--old", "First", "--new", "x")
    heading = git_kb(
        "edit", "sub", "knowledge/workflow.md#1", "--old", "First body.", "--new", "## Third"
    )
    secret = git_kb(
        "edit",
        "sub",
        "knowledge/workflow.md#1",
        "--old",
        "First body.",
        "--new",
        'Notes.\npassword = "hunter2hunter2"',
    )

    assert missing.stderr == "edit: --old does not occur in section 1\n"
    assert several.stderr == "edit: --old occurs 2 times in section 1; it must occur once\n"
    assert heading.stderr == (
        "edit: the substitution changes a heading; use replace to change the outline\n"
    )
    assert secret.stderr == "edit: possible secret in --new (Secret Keyword) at line 2\n"
    for result in (missing, several, heading, secret):
        assert result.returncode == 1
    assert path.read_text(encoding="utf-8") == original


def test_sub_usage_errors(git_kb: Kb) -> None:
    path = _article(git_kb)

    no_new = git_kb("edit", "sub", "knowledge/workflow.md#1", "--old", "First")
    no_fragment = git_kb("edit", "sub", "knowledge/workflow.md", "--old", "a", "--new", "b")
    on_replace = git_kb(
        "edit", "replace", "knowledge/workflow.md#1", "--old", "a", stdin="## First\n"
    )

    assert no_new.stderr == "Usage: kb edit sub LOCATOR --old TEXT --new TEXT\n"
    assert no_fragment.stderr == ("edit: sub needs a section locator: ARTICLE#N, #N.M, or #top\n")
    assert on_replace.stderr == "Unknown option: --old\n"
    for result in (no_new, no_fragment, on_replace):
        assert result.returncode == 1
    assert path.read_text(encoding="utf-8") == ARTICLE


def test_sub_adds_a_footnote_in_the_middle_of_a_paragraph(git_kb: Kb) -> None:
    path = _article(git_kb)
    path.write_text(ARTICLE.replace("First body.", "First. Last."), encoding="utf-8")

    result = git_kb(
        "edit",
        "sub",
        "knowledge/workflow.md#1",
        "--old",
        "First.",
        "--new",
        "First.[^x]\n\n[^x]: Alex, 2026-12-16",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Edited: knowledge/workflow.md\n  knowledge/workflow.md#1 | First\n"
    assert path.read_text(encoding="utf-8") == (
        ARTICLE.replace("First body.", "First.[^x] Last.") + "\n[^x]: Alex, 2026-12-16\n"
    )


def test_sub_refuses_a_secret_that_the_article_text_completes(git_kb: Kb) -> None:
    path = _article(git_kb)
    original = ARTICLE.replace("First body.", 'password = "x"')
    path.write_text(original, encoding="utf-8")
    secret = '"hunter2hunter2"'

    result = git_kb("edit", "sub", "knowledge/workflow.md#1", "--old", '"x"', "--new", secret)

    assert result.returncode == 1
    assert result.stderr == (
        "edit: possible secret in the edited article (Secret Keyword) at line 10\n"
    )
    assert path.read_text(encoding="utf-8") == original


def test_sub_ignores_a_possible_secret_on_a_line_it_does_not_change(git_kb: Kb) -> None:
    path = _article(git_kb)
    flagged = ARTICLE.replace("First body.", 'password = "hunter2hunter2"\n\nFirst body.')
    path.write_text(flagged, encoding="utf-8")

    result = git_kb(
        "edit", "sub", "knowledge/workflow.md#1", "--old", "First body.", "--new", "Revised."
    )

    assert result.returncode == 0, result.stderr
    assert path.read_text(encoding="utf-8") == flagged.replace("First body.", "Revised.")


def test_sub_refuses_a_completed_secret_that_the_article_already_holds(git_kb: Kb) -> None:
    path = _article(git_kb)
    original = ARTICLE.replace("First body.", 'password = "hunter2hunter2"').replace(
        "Second body.", 'password = "x"'
    )
    path.write_text(original, encoding="utf-8")

    result = git_kb(
        "edit", "sub", "knowledge/workflow.md#2", "--old", '"x"', "--new", '"hunter2hunter2"'
    )

    assert result.returncode == 1
    assert "possible secret in the edited article" in result.stderr
    assert path.read_text(encoding="utf-8") == original


def test_sub_ignores_a_possible_secret_whose_line_only_gains_an_ending(git_kb: Kb) -> None:
    path = _article(git_kb)
    flagged = ARTICLE.replace("Second body.\n", 'password = "hunter2hunter2"')
    path.write_bytes(flagged.replace("\n", "\r\n").encode())

    result = git_kb(
        "edit",
        "sub",
        "knowledge/workflow.md#1",
        "--old",
        "First body.",
        "--new",
        "First body.[^x]\n\n[^x]: Source",
    )

    assert result.returncode == 0, result.stderr


def test_sub_across_a_subheading_reports_the_section_it_starts_in(git_kb: Kb) -> None:
    path = _article(git_kb)
    path.write_text(ARTICLE.replace("First body.", "Note.\n\n### Child\n\nNote."), encoding="utf-8")

    result = git_kb(
        "edit",
        "sub",
        "knowledge/workflow.md#1",
        "--old",
        "Note.\n\n### Child",
        "--new",
        "Updated.\n\n### Child",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "Edited: knowledge/workflow.md\n"
        "  knowledge/workflow.md#1 | First\n"
        "  knowledge/workflow.md#1.1 | Child\n"
    )


def test_sub_deletion_reports_the_selected_section(git_kb: Kb) -> None:
    path = _article(git_kb)
    path.write_text(
        ARTICLE.replace("# Workflow\n", "# Workflow\n\nThe lead.\n").replace(
            "First body.\n", "First body.\n\n- Entry.\n\n### Child\n\nChild body.\n"
        ),
        encoding="utf-8",
    )

    lead = git_kb("edit", "sub", "knowledge/workflow.md#top", "--old", "The lead.\n\n", "--new", "")
    # The deleted text ends where the H3 starts, so the next line belongs to another section.
    entry = git_kb("edit", "sub", "knowledge/workflow.md#1", "--old", "- Entry.\n\n", "--new", "")

    for result in (lead, entry):
        assert result.returncode == 0, result.stderr
    assert lead.stdout == "Edited: knowledge/workflow.md\n  knowledge/workflow.md#top | Workflow\n"
    assert entry.stdout == "Edited: knowledge/workflow.md\n  knowledge/workflow.md#1 | First\n"


def test_sub_ending_in_a_line_break_does_not_report_the_next_section(git_kb: Kb) -> None:
    _article(git_kb)

    result = git_kb(
        "edit",
        "sub",
        "knowledge/workflow.md#1",
        "--old",
        "First body.\n\n",
        "--new",
        "Revised.\n\n",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Edited: knowledge/workflow.md\n  knowledge/workflow.md#1 | First\n"
