"""Footnote syntax and section edits that preserve article-level citations."""

import pytest

from kb import lint, model, sections


def test_only_prose_and_citation_text_count_as_footnotes() -> None:
    text = """\
---
title: Example [^front]
updated: 2026-11-30
---
# Example

[^Proof] plus \\[^escaped] and ``code ` [^inline]``.

`multiline example
[^multiline-reference] inside inline code
end of example`.

    [^indented]: indented code

~~~markdown
[^fenced]: fenced code
[^fenced-reference]
~~~

## Last
<!-- kb-section: sources=[^legacy] -->

[^proof]: Alex, 2026-11-30

    Followup [^related].

    ~~~

    [^ignored] `observations/missing.md` [example](missing.md)

    ~~~

        [^nested-code]

[^related]: Alex, 2026-11-29
"""
    document = model.parse("knowledge/example.md", text)
    notes = document.footnotes
    assert [ref.label for ref in notes.references] == ["proof"]
    assert [definition.label for definition in notes.definitions] == ["proof", "related"]
    proof = notes.definitions[0]
    assert [ref.label for ref in proof.references] == ["related"]
    assert proof.observations == ()
    assert [item.message for item in lint.check_document(document)] == [
        "front-matter title differs from H1",
        "deprecated: section marker",
    ]
    assert lint.references(document) == []
    assert document.cited_lines(None)[-1] == "[^related]: Alex, 2026-11-29"
    last = document.section("1")
    assert last is not None
    assert "[^proof]:" not in "\n".join(document.cited_lines(last))


def test_footnote_reference_columns_include_list_and_table_markers() -> None:
    text = (
        "# Example\n\n## History\n\n- 2026-11-01: Parent\n"
        "  - Nested claim.[^list]\n\n"
        "| Claim | Evidence |\n|---|---|\n| Fact | Citation.[^table] |\n\n"
        "[^list]: List source\n[^table]: Table source\n"
    )
    document = model.parse("knowledge/example.md", text)
    references = {reference.label: reference for reference in document.footnotes.references}

    assert references["list"].column == document.lines[references["list"].line].index("[^list]")
    assert references["table"].column == document.lines[references["table"].line].index("[^table]")


def test_section_edits_normalize_placement_and_keep_crlf() -> None:
    original = (
        "# Title\r\n\r\n## First\r\n\r\nFirst.[^a]\r\n\r\n"
        "[^a]: Alex, 2026-11-30\r\n\r\n## Second\r\n\r\nSecond.[^a]"
    )
    result = sections.edit_with_footnotes(original, lambda text: sections.remove(text, "1"))

    assert result.text == (
        "# Title\r\n\r\n## Second\r\n\r\nSecond.[^a]\r\n\r\n[^a]: Alex, 2026-11-30\r\n"
    )


def test_removing_a_section_prunes_its_transitive_citations() -> None:
    original = (
        "# Title\n\n## First\n\nFirst.[^a]\n\n"
        "## Second\n\nSecond.[^keep]\n\n[^a]: [^b]\n"
        "[^b]: Alex, 2026-11-30\n[^keep]: Alex, 2026-10-30\n"
    )
    result = sections.edit_with_footnotes(original, lambda text: sections.remove(text, "1"))

    assert result.text == ("# Title\n\n## Second\n\nSecond.[^keep]\n\n[^keep]: Alex, 2026-10-30\n")


def test_html_comments_and_blocks_do_not_count_as_references() -> None:
    document = model.parse(
        "knowledge/example.md",
        "---\ntitle: Example\nupdated: 2026-11-30\n---\n# Example\n\n"
        "<!-- old [^a] -->\n\nText <!-- inline [^b]\n"
        "more [^missing] --> and visible.[^visible]\n\n"
        "<div>\n[^c]\n[^fake]: HTML content\n</div>\n\n"
        "[^a]: Block comment\n[^b]: Inline comment\n[^c]: HTML block\n[^visible]: Source\n",
    )
    assert [finding.message for finding in lint.check_document(document)] == [
        "unused footnote [^a]",
        "unused footnote [^b]",
        "unused footnote [^c]",
    ]


def test_blockquote_definition_has_one_specific_error() -> None:
    document = model.parse(
        "knowledge/example.md",
        "---\ntitle: Example\nupdated: 2026-11-30\n---\n# Example\n\n"
        "Cited.[^a]\n\n> [^a]: Quoted source.\n",
    )
    assert [finding.message for finding in lint.check_document(document)] == [
        "footnote definition inside a blockquote"
    ]


def test_uncited_footnote_cycle_is_unused() -> None:
    document = model.parse(
        "knowledge/example.md",
        "---\ntitle: Example\nupdated: 2026-11-30\n---\n# Example\n\n"
        "[^a]: See [^b].\n[^b]: See [^a].\n",
    )
    assert [finding.message for finding in lint.check_document(document)] == [
        "unused footnote [^a]",
        "unused footnote [^b]",
    ]


def test_middle_definitions_leave_one_blank_line_and_keep_existing_separators() -> None:
    original = (
        "# Title\n\n## First\n\nFirst.[^a][^b][^c]\n\n"
        "[^a]: Source A\n[^b]: Source B\n \n[^c]: Source C\n\n"
        "## Second\n\nSecond.\n"
    )
    result = sections.edit_with_footnotes(
        original, lambda text: sections.append(text, "2", "More.")
    )

    assert result.text == (
        "# Title\n\n## First\n\nFirst.[^a][^b][^c]\n\n## Second\n\nSecond.\n\n"
        "More.\n\n[^a]: Source A\n[^b]: Source B\n \n[^c]: Source C\n"
    )


@pytest.mark.parametrize(
    "block",
    [
        "## Heading",
        "```\nCode\n```",
        "[^b]: Another source.",
        "- Item",
        "2. Numbered item",
        "> Quotation",
        "<!-- Comment -->",
        "***",
    ],
)
def test_lazy_definition_stops_at_the_next_block(block: str) -> None:
    document = model.parse("", f"# Title\n\nClaim.[^a]\n\n[^a]: Source\nContinued.\n{block}\n")
    note = document.footnotes.definitions[0]

    assert document.lines[note.start : note.end] == ("[^a]: Source", "Continued.")


def test_list_definition_is_left_in_its_container_on_edit() -> None:
    text = "# Title\n\n## First\n\nClaim.[^a]\n\n## Second\n\n- [^a]: Source.\n"
    result = sections.edit_with_footnotes(text, lambda body: sections.append(body, "1", "More."))

    assert result.text.endswith("## Second\n\n- [^a]: Source.\n")
    assert [finding.message for finding in lint.check_document(model.parse("", result.text))] == [
        "front matter missing title",
        "front matter missing updated",
        "footnote definition inside a list item",
    ]


@pytest.mark.parametrize("item", ["    Continued.[^a]", "    - Nested.[^a]"])
def test_lint_counts_a_reference_used_only_in_a_list_item(item: str) -> None:
    document = model.parse(
        "knowledge/example.md",
        "---\ntitle: Example\nupdated: 2026-11-30\n---\n# Example\n\n"
        f"- Parent\n\n{item}\n\n[^a]: Source.\n",
    )

    assert lint.check_document(document) == []
