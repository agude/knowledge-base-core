"""Footnote syntax and section edits that preserve article-level citations."""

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
[^fake-definition]: inside inline code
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
        "deprecated: section marker"
    ]
    assert lint.references(document) == []
    assert document.cited_lines(None)[-1] == "[^related]: Alex, 2026-11-29"
    last = document.section("1")
    assert last is not None
    assert "[^proof]:" not in "\n".join(document.cited_lines(last))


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
