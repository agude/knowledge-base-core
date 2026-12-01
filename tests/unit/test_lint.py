"""Unit tests for article structure and metadata checks."""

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


@pytest.mark.parametrize("path", ["sources/receipt.md", "questions/resolved/q.md"])
def test_historical_records_can_contain_dangling_links(tmp_path: Path, path: str) -> None:
    knowledge = "../" * len(Path(path).parent.parts) + "knowledge"
    document = model.parse(path, f"[Old page]({knowledge}/moved.md#1)\n")

    assert lint.reference_findings(tmp_path, document, {}) == []


def test_missing_and_duplicate_h1_findings() -> None:
    assert inspect(valid_article("## Section\n")) == [(1, "error", "no H1")]
    assert inspect(valid_article("# First\n# Second\n")) == [
        (6, "error", "second H1 (one article, one H1)")
    ]


def test_h1_inside_a_fence_does_not_count() -> None:
    text = valid_article("```markdown\n# Example\n```\n")

    assert inspect(text) == [(1, "error", "no H1")]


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
