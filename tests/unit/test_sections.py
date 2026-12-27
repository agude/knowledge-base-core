"""Unit tests for placing writer-supplied section text in an article."""

import pytest

from kb import model, sections

ARTICLE = """---
title: T
updated: 2026-01-01
sources:
  - observations/archived/a.md
---

# T

Intro.

## One

<!-- kb-section: effective=2026-02-02; sources=observations/archived/x.md -->

Body one.

### Sub

Sub body.

## Two

Body two.
"""


def _outline(text: str) -> list[tuple[str, str]]:
    return [(item.key, item.heading) for item in model.parse("a.md", text).sections]


def test_replace_drops_the_legacy_section_marker() -> None:
    edited = sections.replace(ARTICLE, "1", "## One\n\nNew body.\n\n### Sub\n\nNew sub.\n")

    assert "<!-- kb-section:" not in edited.text
    assert "Body one." not in edited.text
    assert "New body.\n\n### Sub\n\nNew sub.\n\n## Two\n" in edited.text
    assert _outline(edited.text) == [("1", "One"), ("1.1", "Sub"), ("2", "Two")]


def test_replace_with_two_sections_splits_one_and_renumbers_the_rest() -> None:
    edited = sections.replace(ARTICLE, "2", "## Two\n\nFirst half.\n\n## Three\n\nSecond half.")

    assert _outline(edited.text)[-2:] == [("2", "Two"), ("3", "Three")]
    assert edited.text.endswith("## Three\n\nSecond half.\n")


def test_replace_refuses_text_of_another_level() -> None:
    with pytest.raises(sections.EditError, match="is an H2"):
        sections.replace(ARTICLE, "1", "### One\n\nText.")


def test_append_lands_before_the_sections_own_h3() -> None:
    edited = sections.append(ARTICLE, "1", "- Added bullet.")

    assert "Body one.\n\n- Added bullet.\n\n### Sub\n" in edited.text
    assert edited.written is not None


def test_append_refuses_headings() -> None:
    with pytest.raises(sections.EditError, match="must not contain"):
        sections.append(ARTICLE, "2", "## New\n\nText.")


def test_insert_after_an_h2_lands_after_its_h3s() -> None:
    edited = sections.insert(ARTICLE, "1", "after", "## Middle\n\nText.")

    assert _outline(edited.text) == [("1", "One"), ("1.1", "Sub"), ("2", "Middle"), ("3", "Two")]


def test_insert_after_top_makes_a_new_first_h2() -> None:
    edited = sections.insert(ARTICLE, "top", "after", "## Zero\n\nText.")

    assert "Intro.\n\n## Zero\n\nText.\n\n## One\n" in edited.text


def test_insert_an_h3_before_an_h3() -> None:
    edited = sections.insert(ARTICLE, "1.1", "before", "### Pre\n\nText.")

    assert _outline(edited.text)[:3] == [("1", "One"), ("1.1", "Pre"), ("1.2", "Sub")]


@pytest.mark.parametrize(
    ("anchor", "placement", "text", "message"),
    [
        ("1.1", "after", "## New\n\nText.", "relative to an H2"),
        ("1", "before", "### New\n\nText.", "an H3 goes --after an H2"),
        ("top", "before", "## New\n\nText.", "only an H2"),
        ("9", "after", "## New\n\nText.", "no section 9"),
        ("1", "after", "Prose first.\n\n## New", "must start with an H2 or H3"),
        ("1", "after", "## New\n\n# Title", "H1"),
        ("1", "after", "## New\n\n```\nopen fence", "unclosed code fence"),
        ("1", "after", "---\n## New", "front matter delimiter"),
        ("1", "after", "\n\n", "empty"),
    ],
)
def test_insert_refuses_text_or_anchors_that_cannot_be_placed(
    anchor: str, placement: sections.Placement, text: str, message: str
) -> None:
    with pytest.raises(sections.EditError, match=message):
        sections.insert(ARTICLE, anchor, placement, text)


def test_move_an_h2_to_the_front_and_back() -> None:
    moved = sections.move(ARTICLE, "2", "top", "after")
    assert _outline(moved.text) == [("1", "Two"), ("2", "One"), ("2.1", "Sub")]

    back = sections.move(moved.text, "1", "2", "after")
    assert back.text == ARTICLE


def test_move_refuses_itself_and_its_own_h3() -> None:
    with pytest.raises(sections.EditError, match="itself"):
        sections.move(ARTICLE, "1", "1", "after")
    with pytest.raises(sections.EditError, match="relative to an H2"):
        sections.move(ARTICLE, "1", "1.1", "before")


def test_remove_the_last_section_leaves_one_final_newline() -> None:
    edited = sections.remove(ARTICLE, "2")

    assert edited.text.endswith("Sub body.\n")
    assert edited.written is None


def test_unrelated_line_endings_are_preserved() -> None:
    crlf = ARTICLE.replace("\n", "\r\n")

    edited = sections.append(crlf, "2", "Added.")

    assert edited.text == crlf.replace("Body two.\r\n", "Body two.\r\n\r\nAdded.\r\n")


def test_replace_top_rewrites_the_lead_and_keeps_the_h1() -> None:
    edited = sections.replace_top(ARTICLE, "New intro.\n\nSecond paragraph.\n")

    assert "Intro." not in edited.text
    assert "---\n\n# T\n\nNew intro.\n\nSecond paragraph.\n\n## One\n" in edited.text
    assert _outline(edited.text) == _outline(ARTICLE)


def test_replace_top_drops_a_copy_of_the_articles_own_h1() -> None:
    edited = sections.replace_top(ARTICLE, "# T\n\nNew intro.\n")

    assert "---\n\n# T\n\nNew intro.\n\n## One\n" in edited.text
    assert edited.text.count("# T\n") == 1


def test_replace_top_refuses_a_different_h1() -> None:
    with pytest.raises(sections.EditError, match="must not contain an H1"):
        sections.replace_top(ARTICLE, "# Other\n\nNew intro.\n")


def test_replace_top_without_an_h1_starts_after_the_front_matter() -> None:
    text = "---\ntitle: T\n---\n\nOld lead.\n\n## One\n\nBody.\n"

    edited = sections.replace_top(text, "New lead.")

    assert edited.text == "---\ntitle: T\n---\n\nNew lead.\n\n## One\n\nBody.\n"


def test_replace_top_fills_an_empty_lead() -> None:
    text = "---\ntitle: T\n---\n\n# T\n\n## One\n\nBody.\n"

    edited = sections.replace_top(text, "Lead.")

    assert edited.text == "---\ntitle: T\n---\n\n# T\n\nLead.\n\n## One\n\nBody.\n"


def test_append_top_lands_before_the_first_h2() -> None:
    edited = sections.append_top(ARTICLE, "More intro.")

    assert "# T\n\nIntro.\n\nMore intro.\n\n## One\n" in edited.text


@pytest.mark.parametrize("edit", [sections.replace_top, sections.append_top])
def test_lead_edits_refuse_headings(edit: object) -> None:
    with pytest.raises(sections.EditError, match="must not contain H2 or H3"):
        edit(ARTICLE, "### Sub\n\nText.")  # type: ignore[operator]


def test_append_top_without_an_h1_or_lead_keeps_the_front_matter_gap() -> None:
    text = "---\ntitle: T\n---\n\n## One\n\nBody.\n"

    edited = sections.append_top(text, "Lead.")

    assert edited.text == "---\ntitle: T\n---\n\nLead.\n\n## One\n\nBody.\n"


SUB_ARTICLE = """---
title: T
updated: 2026-01-01
---

# T

Lead with a word.

## One

- First entry.[^a]
- Second entry.

### Sub

Sub entry.

#### Detail

Detail text.

## Two

- First entry.

[^a]: `observations/archived/a.md`
"""


def _sub(text: str, key: str, old: str, new: str) -> sections.Edited:
    return sections.edit_with_footnotes(
        text, lambda article: sections.substitute(article, key, old, new)
    )


def test_substitute_changes_one_occurrence_and_keeps_every_other_byte() -> None:
    edited = _sub(SUB_ARTICLE, "1", "- Second entry.", "- Second entry, revised.")

    assert edited.text == SUB_ARTICLE.replace("- Second entry.", "- Second entry, revised.")
    assert edited.written is not None
    assert model.parse("a.md", edited.text).lines[edited.written.start] == (
        "- Second entry, revised."
    )


def test_substitute_is_scoped_to_the_section_and_its_h3s() -> None:
    in_sub = _sub(SUB_ARTICLE, "1", "Sub entry.", "Sub entry, revised.")
    in_h3 = _sub(SUB_ARTICLE, "1.1", "Detail text.", "Detail, revised.")

    assert "Sub entry, revised." in in_sub.text
    assert "Detail, revised." in in_h3.text
    # "- First entry." also occurs in section 2, which the search does not see.
    assert (
        "- First entry, revised.[^a]"
        in _sub(SUB_ARTICLE, "1", "- First entry.", "- First entry, revised.").text
    )


def test_substitute_in_the_lead() -> None:
    edited = _sub(SUB_ARTICLE, "top", "a word", "two words")

    assert "Lead with two words.\n" in edited.text


def test_substitute_refuses_zero_or_several_matches() -> None:
    with pytest.raises(sections.EditError, match="does not occur in section 2"):
        _sub(SUB_ARTICLE, "2", "Second entry", "x")
    with pytest.raises(sections.EditError, match="occurs 3 times in section 1"):
        _sub(SUB_ARTICLE, "1", "entry", "x")
    with pytest.raises(sections.EditError, match="occurs 2 times in section 1"):
        _sub(SUB_ARTICLE, "1", "Detail", "x")
    with pytest.raises(sections.EditError, match="occurs 2 times"):
        sections.substitute("# T\n\n## A\n\naaa\n", "1", "aa", "b")


def test_substitute_skips_the_heading_and_footnote_definitions() -> None:
    with pytest.raises(sections.EditError, match="does not occur in section 2"):
        _sub(SUB_ARTICLE, "2", "Two", "Three")
    with pytest.raises(sections.EditError, match="does not occur in section 2"):
        _sub(SUB_ARTICLE, "2", "observations/archived/a.md", "x")


def test_substitute_refuses_changes_to_the_outline() -> None:
    with pytest.raises(sections.EditError, match="changes a heading"):
        _sub(SUB_ARTICLE, "1", "### Sub", "### Renamed")
    with pytest.raises(sections.EditError, match="changes a heading"):
        _sub(SUB_ARTICLE, "1", "- Second entry.", "- Second entry.\n\n## New")
    with pytest.raises(sections.EditError, match="changes a heading"):
        _sub(SUB_ARTICLE, "1", "Sub entry.", "```text\nSub entry.")


def test_substitute_allows_an_h4_change() -> None:
    edited = _sub(SUB_ARTICLE, "1", "#### Detail", "#### Details")

    assert "#### Details\n" in edited.text


def test_substitute_refuses_an_empty_old_text_and_deletes_with_an_empty_new_text() -> None:
    with pytest.raises(sections.EditError, match="must not be empty"):
        _sub(SUB_ARTICLE, "1", "", "x")

    edited = _sub(SUB_ARTICLE, "1", "- Second entry.\n", "")

    assert "- First entry.[^a]\n\n### Sub" in edited.text
    assert edited.written is None
    assert edited.deleted_from == "1"


def test_substitute_spans_lines_in_the_articles_line_ending() -> None:
    crlf = SUB_ARTICLE.replace("\n", "\r\n")

    edited = _sub(crlf, "1", "- First entry.[^a]\n- Second entry.", "- Only entry.[^a]")

    assert "## One\r\n\r\n- Only entry.[^a]\r\n\r\n### Sub" in edited.text
    assert "\n" not in edited.text.replace("\r\n", "")


def test_substitute_reconciles_footnotes() -> None:
    dropped = _sub(SUB_ARTICLE, "1", "- First entry.[^a]", "- First entry.")
    added = _sub(SUB_ARTICLE, "2", "- First entry.", "- First entry.[^b]\n\n[^b]: Alex, 2026-12-16")

    assert "[^a]:" not in dropped.text
    assert added.text.endswith(
        "- First entry.[^b]\n\n[^a]: `observations/archived/a.md`\n\n[^b]: Alex, 2026-12-16\n"
    )


PARAGRAPH = "# T\n\n## A\n\nFirst. Second. Third.\n\n## B\n\nOther.\n"


@pytest.mark.parametrize("sentence", ["First.", "Second.", "Third."])
def test_substitute_keeps_the_paragraph_around_a_supplied_definition(sentence: str) -> None:
    edited = _sub(PARAGRAPH, "1", sentence, f"{sentence}[^x]\n\n[^x]: Alex, 2026-12-16")

    assert edited.text == (
        PARAGRAPH.replace(sentence, f"{sentence}[^x]") + "\n[^x]: Alex, 2026-12-16\n"
    )


def test_substitute_places_definitions_from_anywhere_in_the_new_text() -> None:
    new = "[^x]: Source X\n\nNew.[^x][^y]\n\n[^y]: Source Y\n    continued\n[^z]: Source Z\n\nMore.[^z]"

    edited = _sub(PARAGRAPH, "1", "First. Second.", new)

    assert edited.text == (
        "# T\n\n## A\n\nNew.[^x][^y]\n\nMore.[^z] Third.\n\n## B\n\nOther.\n\n"
        "[^x]: Source X\n\n[^y]: Source Y\n    continued\n[^z]: Source Z\n"
    )


def test_substitute_updates_an_existing_definition_mid_paragraph() -> None:
    text = "# T\n\n## A\n\nFirst.[^a] Second.\n\n[^a]: Old source\n"

    edited = _sub(text, "1", "First.[^a]", "Revised.[^a]\n\n[^a]: New source")

    assert edited.text == "# T\n\n## A\n\nRevised.[^a] Second.\n\n[^a]: New source\n"


@pytest.mark.parametrize("last_break", ["", "\n"])
def test_substitute_keeps_the_line_break_that_ended_the_old_text(last_break: str) -> None:
    text = "# T\r\n\r\n## A\r\n\r\n- One.\r\n- Two.\r\n- Three.\r\n"

    edited = _sub(text, "1", "- Two.\n", f"- Two.[^x]\n\n[^x]: Source{last_break}")

    assert edited.text == (
        "# T\r\n\r\n## A\r\n\r\n- One.\r\n- Two.[^x]\r\n- Three.\r\n\r\n[^x]: Source\r\n"
    )


def test_substitute_leaves_a_definition_example_in_its_code_fence() -> None:
    text = "# T\n\n## A\n\n```markdown\nClaim.\nMore.\n```\n"

    edited = _sub(text, "1", "Claim.", "Claim.[^x]\n\n[^x]: Source")

    assert edited.text == text.replace("Claim.", "Claim.[^x]\n\n[^x]: Source")


@pytest.mark.parametrize("indent", [" ", "  ", "   "])
def test_substitute_moves_only_the_definition_from_an_indented_line(indent: str) -> None:
    article = f"# T\n\n## One\n\nKeep.[^x]\n\n{indent}First.\nSecond.\n"

    edited = _sub(article, "1", "First.", "[^x]: Source")

    assert edited.text == (f"# T\n\n## One\n\nKeep.[^x]\n\n{indent}\nSecond.\n\n[^x]: Source\n")
    assert edited.deleted_from == "1"


def test_substitute_refuses_to_turn_article_text_into_a_definition() -> None:
    article = "# T\n\n## One\n\nKeep.[^x]\n\n[^x] First.\nSecond.\n"

    with pytest.raises(sections.EditError, match="whole definition"):
        _sub(article, "1", " First.", ": Source")
