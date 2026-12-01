"""Queries over the worktree link index."""

from pathlib import Path

from kb.link_index import LinkIndex


def write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_index_preserves_targets_and_reports_links_to_specific_sections(tmp_path: Path) -> None:
    write(tmp_path, "knowledge/b.md", "# Beta\n\n## Status\n\n### Current state\n\n## Status\n")
    write(
        tmp_path,
        "knowledge/nested/a.md",
        "# Alpha\n\n## Projects\n\n### Beta\n"
        "[Page][beta] [Status](../b.md#STATUS) [Legacy](../b.md#01)\n"
        "[Child](../b.md#current-state) [Second](../b.md#status-1)\n"
        "[Exact](../b.md#Current%20state) [Missing](../missing.md)\n"
        "[Remote](https://example.com/b.md) [Outside](../../../outside.md)\n"
        "[Receipt](../../sources/guide.md)\n"
        "\n[beta]: ../b.md\n\n"
        "[^receipt]: [Footnote](../b.md#status)\n"
        "\n        [Code](../b.md#status)\n",
    )
    index = LinkIndex(tmp_path)

    assert [str(link.target) for link in index.outbound("knowledge/nested/a.md")] == [
        "knowledge/b.md",
        "knowledge/b.md#STATUS",
        "knowledge/b.md#01",
        "knowledge/b.md#current-state",
        "knowledge/b.md#status-1",
        "knowledge/b.md#Current state",
        "knowledge/missing.md",
        "sources/guide.md",
        "knowledge/b.md#status",
    ]
    backlinks = index.inbound("knowledge/b.md")
    assert len(backlinks) == 7
    assert str(backlinks[0].source) == "knowledge/nested/a.md#1.1:6"
    assert str(backlinks[-1].source) == "knowledge/nested/a.md:14"
    assert [link.destination for link in index.inbound("knowledge/b.md", "1")] == [
        "../b.md#STATUS",
        "../b.md#01",
        "../b.md#status",
    ]
    assert index.inbound("knowledge/b.md", "current-state") == (backlinks[3], backlinks[5])
    assert index.inbound("knowledge/b.md", "2") == (backlinks[4],)
    assert index.inbound("knowledge/b.md", "absent") == ()


def test_orphans_ignore_self_links_and_links_from_outside_knowledge(tmp_path: Path) -> None:
    write(tmp_path, "knowledge/a.md", "# A\n\n[Own section](#status)\n\n## Status\n")
    write(tmp_path, "knowledge/b.md", "# B\n\n[C](c.md#status)\n")
    write(tmp_path, "knowledge/c.md", "# C\n\n## Status\n")
    write(tmp_path, "sources/outside.md", "# Outside\n\n[A](../knowledge/a.md)\n")
    write(tmp_path, "knowledge/.hidden.md", "# Hidden\n\n[B](b.md)\n")
    index = LinkIndex(tmp_path)

    assert len(index.inbound("knowledge/a.md")) == 1
    assert index.inbound("knowledge/b.md") == ()
    assert index.orphans() == ["knowledge/a.md", "knowledge/b.md"]


def test_link_decoding_preserves_literal_percent_escapes_in_source_path(tmp_path: Path) -> None:
    directory = "knowledge/notes%20draft"
    source = f"{directory}/a.md"
    target = f"{directory}/b draft.md"
    write(tmp_path, source, "# A\n\n[B](b%20draft.md#status)\n")
    write(tmp_path, target, "# B\n\n## Status\n")

    index = LinkIndex(tmp_path)

    assert str(index.outbound(source)[0].target) == f"{target}#status"
    assert index.inbound(target, "status") == index.outbound(source)


def test_text_mentions_match_visible_whole_words_with_physical_lines(tmp_path: Path) -> None:
    write(
        tmp_path,
        "knowledge/b.md",
        "---\ntitle: Straße\naliases:\n  - B project\n  - C++\n---\n# Straße\n\nB project\n",
    )
    write(
        tmp_path,
        "knowledge/c.md",
        "---\ntitle: B project\n---\n"
        "# C\n\nThe **STRASSE** rollout.\n"
        "## Delivery\n\nB PROJECT and B project again.\n"
        "AB project, B projects, and B project_backup.\n"
        "`B project` <!-- Straße -->\n\n"
        "    B project\n\n"
        "> ~~~\n> B project\n> ~~~\n\n"
        "Start with ``code\nB project` and Straße`` then C++.\n\n"
        "[Reference](<B project.md>) and [label][B project].\n\n"
        "[B project]: b.md\n\n"
        "[^receipt]: B project receipt.\n",
    )
    write(tmp_path, "sources/outside.md", "# B project\n")
    index = LinkIndex(tmp_path)

    mentions = list(index.text_mentions("knowledge/b.md"))

    assert [(str(mention.source), mention.text) for mention in mentions] == [
        ("knowledge/c.md#top:6", "The STRASSE rollout."),
        ("knowledge/c.md#1:9", "B PROJECT and B project again."),
        ("knowledge/c.md#1:20", "then C++."),
        ("knowledge/c.md:26", "B project receipt."),
    ]
