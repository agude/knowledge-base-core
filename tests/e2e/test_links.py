"""End-to-end tests for kb links."""

import pytest

from .harness import Kb


def test_links_show_backlinks_outbound_and_alias_mentions(kb: Kb) -> None:
    for name, content in {
        "a": "# A\n\n## Related\n[Status](b.md#status)\n",
        "b": "---\ntitle: Beta\naliases: B project\n---\n# Beta\n\n## Status\n[Home](a.md)\n",
        "c": "# C\n\n## Projects\nB project is active.\n",
    }.items():
        (kb.content / "knowledge" / f"{name}.md").write_text(content, encoding="utf-8")

    result = kb("links", "knowledge/b.md", "--mentions")

    assert result.returncode == 0
    assert result.stderr == ""
    assert result.stdout == (
        "knowledge/b.md\n\n"
        "Outbound links:\n  knowledge/b.md#1:8 | knowledge/a.md\n\n"
        "Backlinks:\n  knowledge/a.md#1:4 | knowledge/b.md#status\n\n"
        "Text mentions:\n  knowledge/c.md#1:4 | B project is active.\n"
    )
    without_mentions = kb("links", "b.md")
    assert without_mentions.returncode == 0
    assert without_mentions.stdout == result.stdout.split("\nText mentions:")[0]

    (kb.content / "knowledge" / "c.md").write_text("# C\n\nNo mention.\n", encoding="utf-8")
    refreshed = kb("links", "b.md", "--mentions")
    assert refreshed.returncode == 0
    assert refreshed.stdout.endswith("\nText mentions:\n")


@pytest.mark.parametrize("article", ["missing.md", "sources/vendor-guide.md", "knowledge/infra"])
def test_links_require_a_knowledge_article(kb: Kb, article: str) -> None:
    result = kb("links", article)

    assert result.returncode == 1
    assert result.stderr == f"kb links: no knowledge article matches {article}\n"


def test_links_help_and_usage(kb: Kb) -> None:
    usage = "Usage: kb links ARTICLE [--mentions]\n"
    help_result = kb("links", "--help")
    assert help_result.returncode == 0
    assert help_result.stdout.startswith(usage)
    missing = kb("links", "--mentions")
    assert missing.returncode == 1
    assert missing.stderr == usage
