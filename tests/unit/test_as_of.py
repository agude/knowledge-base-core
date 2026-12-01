"""As-of dates in parsed sections and article style warnings."""

from datetime import date

import pytest

from kb import lint, model

ARTICLE = "---\ntitle: Example\nupdated: 2026-11-30\n---\n# Example\n"


def test_section_dates_include_nested_prose_and_skip_code_and_metadata() -> None:
    document = model.parse(
        "knowledge/example.md",
        ARTICLE + "## Status\n"
        "<!-- kb-section: sources=as of 2000-01-01 -->\n"
        "First AS OF 2026-10-14, then as of 2026-11-01.\n"
        "Ignore ``code `as of 2000-01-01` and\n"
        "as of Nov 2000`` here.\n"
        "Escaped \\` text as of 2026-10-15 and `code as of 2000-01-01`.\n"
        "An unmatched ``` run leaves this as of 2026-10-16 in prose.\n"
        "Also ignore as of `code` 2000-01-01.\n"
        "~~~text\n"
        "## 2000-01-01\n"
        "as of 2000-01-01\n"
        "as of 2000/01/01\n"
        "~~~\n"
        "### Open items\n"
        "Check as of\n"
        "2026-06-01.\n"
        "## Empty\n",
    )
    status, open_items, empty = document.sections

    assert document.as_of_dates(status) == (
        date(2026, 10, 14),
        date(2026, 11, 1),
        date(2026, 10, 15),
        date(2026, 10, 16),
        date(2026, 6, 1),
    )
    assert document.as_of_dates(open_items) == (date(2026, 6, 1),)
    assert document.oldest_as_of(status) == date(2026, 6, 1)
    assert document.oldest_as_of(empty) is None
    assert [finding.message for finding in lint.check_document(document)] == [
        "deprecated: section marker",
    ]


def test_as_of_mentions_include_source_columns() -> None:
    document = model.parse(
        "knowledge/example.md",
        ARTICLE + "Current as of 2026-11-01. Later as of 2026-11-02.\n",
    )

    assert [
        (mention.line, mention.column, mention.text) for mention in document.as_of_mentions
    ] == [
        (5, 8, "2026-11-01"),
        (5, 32, "2026-11-02"),
    ]


@pytest.mark.parametrize(
    "written",
    ["Nov 2026", "2026-13-01", "2026/10/14", "2026-1-01", "14 October 2026", "20261014"],
)
def test_malformed_dates_warn_at_the_mention(written: str) -> None:
    document = model.parse("knowledge/example.md", ARTICLE + f"## Status\nOpen as of {written}.\n")

    [finding] = lint.check_document(document)

    assert finding.line == 7
    assert finding.severity == "warning"
    assert finding.message == f"malformed as of date, expected YYYY-MM-DD: {written}"
    assert lint.stale_dates([document]) == []


def test_valid_date_and_ordinary_prose_pass_lint() -> None:
    document = model.parse(
        "knowledge/example.md",
        ARTICLE + "Open as of 2026-11-01.[^current] Open as of today.\n"
        "## Related\n### Links\n\n"
        "[^current]: Alex, 2026-11-01\n",
    )

    assert lint.check_document(document) == []


def test_dated_h2_and_misplaced_related_warn() -> None:
    document = model.parse(
        "knowledge/example.md",
        ARTICLE + "## Related\n## Review 2026-10-14\n### Reviewed Nov 2026\n",
    )

    assert [
        (finding.line, finding.severity, finding.message)
        for finding in lint.check_document(document)
    ] == [
        (6, "warning", "Related must be the last H2"),
        (7, "warning", "H2 heading contains a date"),
    ]


@pytest.mark.parametrize("sections,lines", [(15, 300), (15, 301), (16, 300), (16, 301)])
def test_article_size_thresholds(sections: int, lines: int) -> None:
    body = ARTICLE + "".join(f"## Section {number}\n" for number in range(sections))
    body += "Text\n" * (lines - body.count("\n"))
    document = model.parse("knowledge/example.md", body)

    expected = []
    if sections > 15:
        expected.append("article has 16 H2 sections (max 15)")
    if lines > 300:
        expected.append("article has 301 lines (max 300)")
    assert [finding.message for finding in lint.check_document(document) if finding.line == 1] == (
        expected
    )
