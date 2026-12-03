"""Unit tests for page metadata edits."""

import pytest

from kb import model, page_move


@pytest.mark.parametrize(
    ("old_title", "old_h1", "new_title", "expected_heading", "expected_note", "ending"),
    [
        ("Old", "Old", "New", "# New", "", "\n"),
        (
            "Old",
            "Other",
            "New",
            "# Other",
            "\nNote: kept the existing H1 because it differs from the old title.",
            "\n",
        ),
        (
            "Old",
            None,
            "New",
            "Body without an H1.",
            "\nNote: the article has no H1 to update.",
            "\n",
        ),
        ("Old", "Old", "New", "# New", "", "\r\n"),
        ("Old", "Old", "New #", "# New # #", "", "\n"),
    ],
)
def test_title_edits_rewrite_only_an_h1_that_matches_the_old_title(
    old_title: str,
    old_h1: str | None,
    new_title: str,
    expected_heading: str,
    expected_note: str,
    ending: str,
) -> None:
    article = (
        f"---{ending}title: {old_title}{ending}updated: 2026-10-20{ending}---{ending}{ending}"
        + (f"# {old_h1}{ending}" if old_h1 is not None else f"Body without an H1.{ending}")
    )

    document = model.parse("knowledge/page.md", article)
    edited, note = page_move.edit_title(article, document, new_title, keep_alias=False)

    assert (note or "") == expected_note.removeprefix("\n")
    assert f'title: "{new_title}"{ending}' in edited
    assert expected_heading + ending in edited
