"""Unit tests for article structure and metadata checks."""

from pathlib import Path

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
    assert not lint.fragment_resolves(document, "example")
    assert lint.fragment_resolves(document, "Exact Heading!")
    assert lint.fragment_resolves(document, "exact-heading")
    assert lint.fragment_resolves(document, "Child Heading")
    assert lint.fragment_resolves(document, "child-heading")
    assert not lint.fragment_resolves(document, "Deep Heading")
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


def test_wikilinks_read_targets_fragments_and_labels() -> None:
    document = model.parse(
        "knowledge/source.md",
        valid_article(
            "# Source\n"
            "See [[alpha]], [[beta#Some Heading|label]], and ![[gamma]].\n"
            "| a | [[delta\\|shown]] |\n"
            "`[[code]]`\n"
            "```\n[[fenced]]\n```\n"
            "\\[[escaped]]\n"
        ),
    )

    assert [(link.line, link.target, link.fragment) for link in lint.wikilinks(document)] == [
        (6, "alpha", None),
        (6, "beta", "Some Heading"),
        (6, "gamma", None),
        (7, "delta", None),
    ]


def test_resolve_wikilink_follows_quartz_shortest_resolution() -> None:
    pages = [
        "knowledge/home/house.md",
        "knowledge/home/notes.md",
        "knowledge/work/notes.md",
        "knowledge/notes.md",
        "knowledge/work/plan-a.md",
    ]
    source = "knowledge/home/house.md"

    assert lint.resolve_wikilink(source, "house", pages) == ["knowledge/home/house.md"]
    assert lint.resolve_wikilink(source, "plan a", pages) == ["knowledge/work/plan-a.md"]
    assert lint.resolve_wikilink(source, "work/notes.md", pages) == ["knowledge/work/notes.md"]
    assert lint.resolve_wikilink(source, "notes", pages) == ["knowledge/notes.md"]
    assert lint.resolve_wikilink(source, "", pages) == [source]
    assert lint.resolve_wikilink(source, "missing", pages) == []
    assert lint.resolve_wikilink(source, "notes", pages[:3]) == [
        "knowledge/home/notes.md",
        "knowledge/work/notes.md",
    ]


def test_reference_findings_check_wikilink_targets_and_headings(tmp_path: Path) -> None:
    for path in ("home/notes.md", "work/notes.md", "home/house.md"):
        (tmp_path / "knowledge" / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "knowledge" / path).write_text(
            valid_article("# House\n## Front Door\n#### Paint (2026)\n"), encoding="utf-8"
        )
    document = model.parse(
        "knowledge/source.md",
        valid_article(
            "# Source\n## Local\n"
            "[[house#Front Door]] [[house#paint-2026]] [[house#^block]] [[#Local]]\n"
            "[[house#Back Door]]\n"
            "[[gone]] [[notes]] ![[photo.png]]\n"
        ),
    )

    findings = lint.reference_findings(tmp_path, document, {document.path: document})

    assert [(finding.line, finding.message) for finding in findings] == [
        (8, "missing wikilink heading '#Back Door': [[house#Back Door]]"),
        (9, "missing wikilink target: [[gone]]"),
        (
            9,
            "ambiguous wikilink target: [[notes]] matches "
            "knowledge/home/notes.md, knowledge/work/notes.md",
        ),
    ]
