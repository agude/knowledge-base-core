"""Unit tests for placing writer-supplied section text in an article."""

import pytest

from kb import markdown, model, sections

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


@pytest.mark.parametrize(
    "replacement",
    [
        "## One `\n<!-- kb-section: ttl=5 -->\n\nRun `ls`.\n",
        "## One\n<!-- kb-section: ttl=5; sources=old` -->\n\nRun `ls`.\n",
        "## One\n\nRun `ls`.\n\n<!-- kb-section: ttl=5 -->\n",
    ],
    ids=["stray-before-marker", "unclosed-on-marker-line", "closed-span-before-marker"],
)
def test_replace_removes_legacy_markers_near_inline_backticks(replacement: str) -> None:
    edited = sections.replace(ARTICLE, "1", replacement)
    replaced_section = model.parse("", edited.text).section("1")

    assert "<!-- kb-section:" not in edited.text
    assert replaced_section is not None
    assert "ttl" not in replaced_section.meta


def test_markerless_stripping_does_not_parse_code_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def code_blocks(lines: tuple[str, ...]) -> frozenset[int]:
        calls.append(lines)
        return frozenset()

    monkeypatch.setattr(markdown, "code_block_lines", code_blocks)

    sections.strip_legacy_markers("# Page\n\nBody.\n")
    assert calls == []

    sections.strip_legacy_markers("# Page\n\n## Section\n<!-- kb-section: ttl=5 -->\n")
    assert len(calls) == 1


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


def test_supersede_preserves_h3s_and_only_prunes_removed_body_citations() -> None:
    text = (
        "# T\n\n## Status\n\nOld status.[^old]\n\n"
        "### Details\n\nDetails remain.[^details]\n\n"
        "## Related\n\n- [Index](index.md)\n\n"
        "[^old]: Alex, 2026-01-01\n[^details]: Alex, 2026-01-02\n"
    )

    edited = sections.supersede(
        text,
        "1",
        "New status.",
        "- 2026-02-01: Replaced the old status.[^new]",
        "new",
        "Alex, 2026-02-01",
    )

    assert "## Status\n\nNew status.\n\n### Details\n\nDetails remain.[^details]" in edited.text
    assert "[^old]:" not in edited.text
    assert "[^details]: Alex, 2026-01-02" in edited.text
    assert "[^new]: Alex, 2026-02-01" in edited.text


@pytest.mark.parametrize(
    ("related", "expected_order"),
    [
        (False, "## Status\n\nNew status.\n\n## Other\n\nBody.\n\n## History\n"),
        (True, "## Other\n\nBody.\n\n## History\n"),
    ],
)
def test_supersede_creates_history_at_the_expected_h2_position(
    related: bool, expected_order: str
) -> None:
    text = "# T\n\n## Status\n\nOld.\n\n## Other\n\nBody.\n"
    if related:
        text += "\n## Related\n\n- [Index](index.md)\n"

    edited = sections.supersede(
        text,
        "1",
        "New status.",
        "- 2026-02-01: Replaced the old status.[^new]",
        "new",
        "Alex, 2026-02-01",
    )

    assert expected_order in edited.text
    if related:
        assert edited.text.index("## History") < edited.text.index("## Related")


def test_supersede_appends_tightly_and_keeps_history_h3s() -> None:
    text = (
        "# T\n\n## Status\n\nOld.\n\n## History\n\n"
        "- 2026-01-01: Original.[^old]\n\n### Details\n\nHistory detail.\n\n"
        "## Related\n\n- [Index](index.md)\n\n[^old]: Alex, 2026-01-01\n"
    )

    edited = sections.supersede(
        text,
        "1",
        "New status.",
        "- 2026-02-01: Replaced the old status.[^new]",
        "new",
        "Alex, 2026-02-01",
    )

    assert (
        "## History\n\n- 2026-01-01: Original.[^old]\n"
        "- 2026-02-01: Replaced the old status.[^new]\n\n### Details\n"
    ) in edited.text
    assert "History detail." in edited.text
    assert "[^old]: Alex, 2026-01-01\n[^new]: Alex, 2026-02-01\n" in edited.text


@pytest.mark.parametrize(
    ("history", "expected_item", "tight", "line_ending"),
    [
        ("- 2026-01-01: Original.[^old]\n", "- 2026-02-01: Replaced it.[^new]", True, "\n"),
        ("- 2026-01-01: Original.[^old]\n", "- 2026-02-01: Replaced it.[^new]", True, "\r\n"),
        ("* 2026-01-01: Original.[^old]\n", "* 2026-02-01: Replaced it.[^new]", True, "\n"),
        ("+ 2026-01-01: Original.[^old]\n", "+ 2026-02-01: Replaced it.[^new]", True, "\n"),
        ("4. 2026-01-01: Original.[^old]\n", "5. 2026-02-01: Replaced it.[^new]", True, "\n"),
        ("3) 2026-01-01: Original.[^old]\n", "4) 2026-02-01: Replaced it.[^new]", True, "\n"),
        (
            "* 2026-01-01: Original.[^old]\n\n* 2026-01-15: Another.[^other]\n",
            "\n* 2026-02-01: Replaced it.[^new]",
            False,
            "\n",
        ),
        (
            "3. 2026-01-01: Original.[^old]\n\n4. 2026-01-15: Another.[^other]\n",
            "\n5. 2026-02-01: Replaced it.[^new]",
            False,
            "\n",
        ),
    ],
)
def test_supersede_reuses_history_list_style_and_tightness(
    history: str, expected_item: str, tight: bool, line_ending: str
) -> None:
    text = ("# T\n\n## Status\n\nOld.\n\n## History\n\n" + history).replace("\n", line_ending)

    edited = sections.supersede(
        text,
        "1",
        "New status.",
        "- 2026-02-01: Replaced it.[^new]",
        "new",
        None,
    )

    expected_item = expected_item.replace("\n", line_ending)
    history_body = edited.text.split(f"## History{line_ending * 2}", 1)[1]
    assert expected_item in edited.text
    assert (line_ending * 2 not in history_body) is tight


@pytest.mark.parametrize(("marker", "next_marker"), [("9.", "10."), ("9)", "10)")])
def test_supersede_keeps_multiline_history_inside_a_wider_ordered_marker(
    marker: str, next_marker: str
) -> None:
    text = f"# T\n\n## Status\n\nOld.\n\n## History\n\n{marker} 2026-01-01: Original.[^old]\n"

    edited = sections.supersede(
        text,
        "1",
        "New status.",
        "- 2026-02-01: Replaced it.\n  Additional detail.[^new]",
        "new",
        None,
    )

    assert f"{next_marker} 2026-02-01: Replaced it.\n    Additional detail.[^new]" in edited.text


def test_supersede_keeps_crlf_line_endings() -> None:
    text = "# T\n\n## Status\n\nOld.\n"
    crlf = text.replace("\n", "\r\n")

    edited = sections.supersede(
        crlf,
        "1",
        "New status.",
        "- 2026-02-01: Replaced the old status.[^new]",
        "new",
        "Alex, 2026-02-01",
    )

    assert "\n" not in edited.text.replace("\r\n", "")
    assert edited.text.endswith("[^new]: Alex, 2026-02-01\r\n")


def test_supersede_keeps_multiline_history_inside_its_list_item() -> None:
    text = "# T\n\n## Status\n\nOld.\n"

    edited = sections.supersede(
        text,
        "1",
        "New status.",
        "- 2026-02-01: Replaced the old status.\n  More detail.[^new]",
        "new",
        "Alex, 2026-02-01",
    )

    assert "- 2026-02-01: Replaced the old status.\n  More detail.[^new]" in edited.text


def test_supersede_reuses_an_identical_existing_label() -> None:
    text = (
        "# T\n\n## Status\n\nOld.\n\n## History\n\n"
        "- 2026-01-01: Earlier value.[^shared]\n\n"
        "[^shared]: Alex, 2026-01-01\n"
    )

    edited = sections.supersede(
        text,
        "1",
        "New status.",
        "- 2026-02-01: Replaced the old status.[^shared]",
        "shared",
        "Alex, 2026-01-01",
    )

    assert "- 2026-01-01: Earlier value.[^shared]" in edited.text
    assert "- 2026-02-01: Replaced the old status.[^shared]" in edited.text
    assert edited.text.count("[^shared]:") == 1
    assert "[^shared]: Alex, 2026-01-01" in edited.text


def test_supersede_refuses_to_change_an_existing_multiline_label() -> None:
    text = (
        "# T\n\n## Status\n\nOld.\n\n## History\n\n"
        "- 2026-01-01: Earlier value.[^shared]\n\n"
        "[^shared]: Alex, 2026-01-01\n    Supporting detail.\n"
    )
    result: sections.Edited | None = None

    with pytest.raises(sections.EditError, match="already has a different definition"):
        result = sections.supersede(
            text,
            "1",
            "New status.",
            "- 2026-02-01: Replaced the old status.[^shared]",
            "shared",
            "Alex, 2026-02-02",
        )

    assert result is None


def test_supersede_preserves_a_multiline_definition_for_direct_callers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        "# T\n\n## Status\n\nOld.\n\n## History\n\n"
        "- 2026-01-01: Earlier value.[^shared]\n\n"
        "[^shared]: Alex, 2026-01-01\n    Supporting detail.\n"
    )

    original_supersede = sections.supersede
    calls = 0

    def count_supersede_calls(
        article: str,
        key: str,
        replacement: str,
        history_entry: str,
        label: str,
        definition: str | None,
    ) -> sections.Edited:
        nonlocal calls
        calls += 1
        return original_supersede(article, key, replacement, history_entry, label, definition)

    monkeypatch.setattr(sections, "supersede", count_supersede_calls)
    edited = sections.supersede(
        text,
        "1",
        "New status.",
        "- 2026-02-01: Replaced the old status.[^shared]",
        "shared",
        "Alex, 2026-01-01\nSupporting detail.",
    )

    assert "[^shared]: Alex, 2026-01-01\n    Supporting detail.\n" in edited.text
    assert edited.text.count("[^shared]:") == 1
    assert calls == 1


@pytest.mark.parametrize(
    ("key", "message"),
    [("top", "cannot target #top"), ("2", "cannot target the ## History section")],
)
def test_supersede_refusals_do_not_change_the_article(key: str, message: str) -> None:
    text = "# T\n\n## Status\n\nOld.\n\n## History\n\n- 2026-01-01: Previous.[^old]\n"
    result: sections.Edited | None = None

    with pytest.raises(sections.EditError, match=message):
        result = sections.supersede(
            text, key, "New status.", "- 2026-02-01: Replaced it.[^new]", "new", "Alex, 2026-02-01"
        )

    assert result is None
