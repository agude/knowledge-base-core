"""Tests for local links considered by the curation rebase guard."""

import pytest

from kb import curate_conflicts, model


@pytest.mark.parametrize(
    ("name", "body", "expected"),
    [
        (
            "nested list link",
            "- Parent\n  - [target](target.md)\n",
            {"knowledge/target.md"},
        ),
        (
            "table link",
            "| Page | Link |\n| --- | --- |\n| target | [open](target.md) |\n",
            {"knowledge/target.md"},
        ),
        (
            "fenced code is ignored",
            "```markdown\n[not a link](target.md)\n```\n",
            set(),
        ),
        (
            "inline code is ignored",
            "Use `[not a link](target.md)` as an example.\n",
            set(),
        ),
        (
            "CRLF link",
            "[target](target.md)\r\n",
            {"knowledge/target.md"},
        ),
        (
            "abbreviated link label with fragment and query",
            "[NAS][nas]\n\n[nas]: target.md?view=short#status\n",
            {"knowledge/target.md"},
        ),
        (
            "external link is ignored",
            "[target](https://example.invalid/target.md)\n",
            set(),
        ),
        (
            "normalized parent path",
            "[target](./nested/../target.md)\n",
            {"knowledge/target.md"},
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_linked_targets_uses_markdown_links(name: str, body: str, expected: set[str]) -> None:
    document = model.parse("knowledge/workflow.md", body)

    assert curate_conflicts.linked_targets(document) == expected
