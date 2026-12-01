"""Unit tests for article structure and metadata checks."""

from dataclasses import replace
from pathlib import Path

import pytest

from kb import lint, model


def inspect(text: str) -> list[tuple[int, str, str]]:
    """Return line, severity, and message for a synthetic article."""
    document = model.parse("knowledge/test.md", text)
    return [
        (finding.line, finding.severity, finding.message)
        for finding in lint.check_document(document)
    ]


def valid_article(body: str) -> str:
    """An article with valid required front matter."""
    return f"---\ntitle: Example\nupdated: 2026-10-20\n---\n{body}"


def v8_findings(body: str) -> list[tuple[int, str]]:
    """Return V8 findings from an otherwise valid migrated article."""
    document = model.parse("knowledge/test.md", valid_article(f"# Example\n\n{body}"))
    return [
        (finding.line, finding.message)
        for finding in lint.check_document(document)
        if finding.message.startswith("V8:")
    ]


@pytest.mark.parametrize("path", ["sources/receipt.md", "questions/resolved/q.md"])
def test_historical_records_can_contain_dangling_links(tmp_path: Path, path: str) -> None:
    knowledge = "../" * len(Path(path).parent.parts) + "knowledge"
    document = model.parse(path, f"[Old page]({knowledge}/moved.md#1)\n")

    assert lint.reference_findings(tmp_path, document, {}) == []


@pytest.mark.parametrize(
    "items",
    [
        "- 2026-11-01: Parent.[^proof]\n  - nested child without a date or citation",
        "- 2026-11-01: Parent\n  - nested child cites the parent.[^proof]",
        "- 2026-11-01: Parent\n\n  Continuation paragraph cites the parent.[^proof]",
        "- 2026-11-01: Parent.[^proof]\n\n  - nested child after a blank line",
        "- 2026-11-01: Parent.[^proof]\n  1. nested ordered child",
    ],
)
def test_v8_checks_only_top_level_history_items_and_cites_the_whole_item(items: str) -> None:
    assert v8_findings(f"## History\n\n{items}\n\n[^proof]: Alex, 2026-11-01\n") == []


@pytest.mark.parametrize("heading", ["Decisions", "History"])
def test_v8_checks_list_items_in_h3_subsections(heading: str) -> None:
    assert v8_findings(f"## {heading}\n\n### Earlier\n\n- Old entry without a date.[^proof]\n") == [
        (11, f"V8: {heading} list entry must start with a YYYY-MM-DD date"),
    ]


def test_v8_ignores_a_list_inside_a_footnote_definition() -> None:
    assert (
        v8_findings(
            "## History\n\n- 2026-11-01: Parent.[^proof]\n\n"
            "[^proof]: Supporting detail.\n\n    - a list inside the footnote definition\n"
        )
        == []
    )


def test_v8_skips_history_list_lines_marked_as_footnote_definitions() -> None:
    document = model.parse(
        "knowledge/test.md",
        valid_article("# Example\n\n## History\n\n- This is not a History entry.\n"),
    )
    list_line = next(index for index, line in enumerate(document.lines) if line.startswith("- "))
    footnotes = replace(document.footnotes, definition_lines=frozenset({list_line}))
    document.__dict__["footnotes"] = footnotes
    findings: list[lint.Finding] = []

    lint._check_v8(document, findings)

    assert findings == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "## Status\n\n- Current as of 2026-11-01 in a list item.\n",
            [(9, "V8: sentence with an as-of date must cite a footnote")],
        ),
        (
            "## Status\n\n| Claim | Evidence |\n|---|---|\n"
            "| Fact as of 2026-11-01. | Other cell.[^proof] |\n\n"
            "[^proof]: Alex, 2026-11-01\n",
            [(11, "V8: sentence with an as-of date must cite a footnote")],
        ),
        (
            "## Status\n\n| Claim | Evidence |\n|---|---|\n"
            r"| x \| y as of 2026-11-01 | z[^proof] |" + "\n\n"
            "[^proof]: Alex, 2026-11-01\n",
            [(11, "V8: sentence with an as-of date must cite a footnote")],
        ),
        (
            "## Status\n\n    Current as of 2026-11-01 in indented code.\n"
            "\n```text\nAlso as of 2026-11-02 in a fence.\n```\n",
            [],
        ),
    ],
)
def test_v8_checks_markdown_blocks_and_skips_both_code_block_forms(
    body: str, expected: list[tuple[int, str]]
) -> None:
    assert v8_findings(body) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Current as of 2026-11-01 e.g. one example.[^proof]",
        "Current as of 2026-11-01 i.e. one explanation.[^proof]",
        "Current as of 2026-11-01 vs. another value.[^proof]",
        "Current as of 2026-11-01 etc. more details.[^proof]",
        "Current as of 2026-11-01 cf. the earlier rule.[^proof]",
        "Current as of 2026-11-01 Fig. 2 shows the result.[^proof]",
        "Current as of 2026-11-01 No. 2 is active.[^proof]",
        "Current as of 2026-11-01 in the U.S. today.[^proof]",
        "Current as of 2026-11-01... more detail.[^proof]",
        "Current as of 2026-11-01 at https://example.com/v2.3/path?q=a.b.[^proof]",
        "Version 3.14 is current as of 2026-11-01.[^proof]",
        "Version v2.3.1 is current as of 2026-11-01.[^proof]",
        "Current as of 2026-11-01. [^proof]",
        "Current as of 2026-11-01 from A. Person.[^proof]",
    ],
)
def test_v8_keeps_abbreviations_urls_versions_and_spaced_citations_in_one_sentence(
    text: str,
) -> None:
    assert v8_findings(f"## Status\n\n{text}\n\n[^proof]: Alex, 2026-11-01\n") == []


def test_v8_does_not_borrow_a_later_sentence_citation() -> None:
    assert v8_findings(
        "## Status\n\nCurrent as of 2026-11-01. A later sentence.[^proof]\n\n"
        "[^proof]: Alex, 2026-11-01\n"
    ) == [(9, "V8: sentence with an as-of date must cite a footnote")]


@pytest.mark.parametrize("ending", ["config.", "piano.", "casino.", "plan a.", "Arduino.", "file."])
def test_v8_splits_sentences_after_non_abbreviations(ending: str) -> None:
    assert v8_findings(
        "## Status\n\n"
        f"X as of 2026-11-01 in the {ending} Later fact.[^proof]\n\n"
        "[^proof]: Alex, 2026-11-01\n"
    ) == [(9, "V8: sentence with an as-of date must cite a footnote")]


@pytest.mark.parametrize("entry", ["2026-12-01- y[^proof]", "2026-11-01x y[^proof]"])
def test_v8_rejects_invalid_leading_date_boundaries(entry: str) -> None:
    assert v8_findings(f"## History\n\n- {entry}\n\n[^proof]: Alex, 2026-11-01\n") == [
        (9, "V8: History list entry must start with a YYYY-MM-DD date")
    ]


def test_missing_and_duplicate_h1_findings() -> None:
    assert inspect(valid_article("## Section\n")) == [(1, "error", "no H1")]
    assert inspect(valid_article("# Example\n# Second\n")) == [
        (6, "error", "second H1 (one article, one H1)")
    ]


def test_h1_inside_a_fence_does_not_count() -> None:
    text = valid_article("```markdown\n# Example\n```\n")

    assert inspect(text) == [(1, "error", "no H1")]


@pytest.mark.parametrize(
    ("body", "ending", "expected"),
    [
        (
            f"# Example\n\n{lint.TEMPLATE_PLACEHOLDER}\n",
            "\n",
            ["unfinished page template placeholder"],
        ),
        (
            f"# Example\n\n{lint.EXTRACT_PLACEHOLDER}\n",
            "\n",
            ["unfinished extracted section summary"],
        ),
        (
            f"# Example\n\n{lint.TEMPLATE_PLACEHOLDER}\n{lint.EXTRACT_PLACEHOLDER}\n",
            "\n",
            [
                "unfinished page template placeholder",
                "unfinished extracted section summary",
            ],
        ),
        (
            f"# Example\n\n- {lint.TEMPLATE_PLACEHOLDER}\n  - {lint.EXTRACT_PLACEHOLDER}\n",
            "\n",
            [],
        ),
        (
            f"# Example\n\n| Summary |\n|---|\n| {lint.TEMPLATE_PLACEHOLDER} |\n",
            "\n",
            [],
        ),
        (
            f"# Example\n\n```markdown\n{lint.TEMPLATE_PLACEHOLDER}\n```\n",
            "\n",
            [],
        ),
        (
            f"# Example\n\n    {lint.EXTRACT_PLACEHOLDER}\n",
            "\n",
            [],
        ),
        (
            f"# Example\n\n{lint.TEMPLATE_PLACEHOLDER}\n",
            "\r\n",
            ["unfinished page template placeholder"],
        ),
    ],
)
def test_placeholders_are_errors_only_as_markdown_prose(
    body: str, ending: str, expected: list[str]
) -> None:
    text = valid_article(body).replace("\n", ending)
    document = model.parse("knowledge/test.md", text)

    assert [
        (finding.severity, finding.message)
        for finding in lint.check_document(document)
        if finding.message
        in {"unfinished page template placeholder", "unfinished extracted section summary"}
    ] == [("error", message) for message in expected]


def test_unclosed_fence_is_reported_at_its_opening_line() -> None:
    text = valid_article("# Example\n## Section\n~~~python\n")

    assert inspect(text) == [(7, "error", "unclosed code fence")]


def test_malformed_marker_syntax_is_an_error_and_trailing_links_remain_visible() -> None:
    text = valid_article(
        "# Example\n## Section\n<!-- kb-section status=current -->\n"
        "<!-- kb-section: [hidden](hidden.md) --> [visible](visible.md)\n"
    )

    assert inspect(text) == [
        (7, "error", "malformed section metadata comment opener"),
        (8, "error", "section metadata has trailing text"),
    ]
    document = model.parse("knowledge/example.md", text)
    assert [(reference.line, reference.destination) for reference in lint.references(document)] == [
        (8, "visible.md")
    ]


def test_front_matter_title_and_updated_are_checked() -> None:
    text = "---\ntitle: Example\nupdated: 2026-02-30\n---\n# Example\n"

    assert inspect(text) == [
        (3, "error", "updated is not a YYYY-MM-DD date"),
    ]


def test_long_and_duplicate_h2_sections_are_warnings() -> None:
    long_section = "## Same\n" + "body\n" * 50
    text = valid_article("# Example\n" + long_section + "## Same\n")

    assert inspect(text) == [
        (6, "warning", "H2 is 51 lines (max 50): Same"),
        (57, "warning", "duplicate H2 text: Same"),
    ]


def test_fragments_accept_kb_locators_exact_headings_and_ascii_slugs() -> None:
    document = model.parse(
        "knowledge/target.md",
        valid_article(
            "# Example\n## Exact Heading!\n### Child Heading\n#### Deep Heading\n"
            "```markdown\n## Hidden Heading\n```\n## Legacy -- Anchor\n"
        ),
    )

    assert lint.fragment_resolves(document, "title")
    assert lint.fragment_resolves(document, "top")
    assert lint.fragment_resolves(document, "1")
    assert lint.fragment_resolves(document, "01")
    assert not lint.fragment_resolves(document, "Example")
    assert lint.fragment_resolves(document, "example")
    assert lint.fragment_resolves(document, "Exact Heading!")
    assert lint.fragment_resolves(document, "exact-heading")
    assert lint.fragment_resolves(document, "Child Heading")
    assert lint.fragment_resolves(document, "child-heading")
    assert not lint.fragment_resolves(document, "Deep Heading")
    assert lint.fragment_resolves(document, "deep-heading")
    assert not lint.fragment_resolves(document, "Hidden Heading")
    assert not lint.fragment_resolves(document, "missing")
    assert not lint.fragment_resolves(document, "9" * 5000)
    assert lint.fragment_resolves(document, "EXACT-HEADING")
    assert lint.fragment_resolves(document, "Child-Heading")
    assert lint.fragment_resolves(document, "legacy-anchor")
    for fragment in ("exact-heading!!!", "Exact Heading?", "EXACT HEADING", "exact-headingİ"):
        assert not lint.fragment_resolves(document, fragment)


def test_links_with_parentheses_and_reference_labels_keep_their_destinations() -> None:
    document = model.parse(
        "knowledge/source.md",
        valid_article(
            "# Source\n"
            '[inline](guide(v2).md "Guide")\n'
            "[full][Guide label]\n[collapsed][]\n[shortcut]\n"
            "\n[guide LABEL]: guide(v2).md\n"
            "[collapsed]: <guide(v2).md#Exact Heading!>\n"
            "[shortcut]: missing.md\n"
        ),
    )

    assert [(reference.line, reference.destination) for reference in lint.references(document)] == [
        (6, "guide(v2).md"),
        (7, "guide(v2).md"),
        (8, "guide(v2).md#Exact Heading!"),
        (9, "missing.md"),
    ]


def test_reference_findings_check_reference_links_and_exact_anchors(tmp_path: Path) -> None:
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    (knowledge / "guide(v2).md").write_text(
        valid_article("# Guide\n## Exact Heading!\n"), encoding="utf-8"
    )
    document = model.parse(
        "knowledge/source.md",
        valid_article(
            "# Source\n[valid](guide(v2).md#exact-heading)\n"
            "[broken][missing]\n[wrong](guide(v2).md#Exact-Heading!)\n"
            "[missing]: missing.md\n"
        ),
    )

    findings = lint.reference_findings(tmp_path, document, {})

    assert [(finding.line, finding.message) for finding in findings] == [
        (7, "missing local Markdown link target: missing.md"),
        (
            8,
            "missing local Markdown link anchor '#Exact-Heading!': guide(v2).md#Exact-Heading!",
        ),
    ]


def test_references_skip_legacy_metadata_and_code() -> None:
    document = model.parse(
        "knowledge/source.md",
        "---\n"
        "title: Source\n"
        "sources:\n"
        "  - first.md\n"
        "  - second.md#section\n"
        "---\n"
        "# Source\n"
        "[body](third.md)\n"
        "`[inline](inline.md)`\n"
        "```markdown\n"
        "[fenced](fenced.md)\n"
        "```\n"
        "## Section\n"
        "<!-- kb-section: sources=fourth.md, fifth.md#part; "
        "label=[not a link](missing-meta-link.md) -->\n",
    )

    assert [(reference.destination, reference.line) for reference in lint.references(document)] == [
        ("third.md", 8),
    ]


def test_numeric_fragment_can_name_a_heading_slug(tmp_path: Path) -> None:
    target = tmp_path / "knowledge/report.md"
    target.parent.mkdir()
    target.write_text("# Report\n\n## 2024\n", encoding="utf-8")
    source = model.parse("knowledge/source.md", "[Year](report.md#2024)\n")

    assert lint.reference_findings(tmp_path, source, {}) == []


@pytest.mark.parametrize("directory", ["observations/archived", "sources"])
def test_numeric_fragment_can_select_an_immutable_record_section(
    tmp_path: Path, directory: str
) -> None:
    target = tmp_path / directory / "report.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Report\n\n## Summary\n", encoding="utf-8")
    source = model.parse("knowledge/source.md", f"[Summary](../{directory}/report.md#1)\n")

    assert lint.reference_findings(tmp_path, source, {}) == []


@pytest.mark.parametrize("directory", ["sources", "questions/resolved"])
def test_historical_links_skip_only_missing_target_and_anchor_checks(
    tmp_path: Path, directory: str
) -> None:
    root = tmp_path / "content"
    target = root / directory / "report.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Report\n", encoding="utf-8")
    escape = "../" * (directory.count("/") + 2) + "outside.md"
    source = model.parse(
        f"{directory}/source.md",
        f"[Escape]({escape}) [Missing](missing.md) [Anchor](report.md#missing).[^note]\n\n"
        "[^note]: `observations/archived/missing.md#1`\n",
    )

    findings = lint.reference_findings(root, source, {})

    assert [finding.message for finding in findings] == [
        f"local Markdown link escapes content root: {escape}",
        "unresolved footnote observation: observations/archived/missing.md#1",
    ]
