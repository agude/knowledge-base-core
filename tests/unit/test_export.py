"""Tests for the site export transformations and generated content."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from kb import export, git, locators, model
from kb.errors import KbError
from kb.question import Claim


@pytest.mark.parametrize("field", ["kind", "private", "recheck"])
def test_export_drops_retired_page_fields(field: str) -> None:
    text = f"---\ntitle: Page\n{field}: old\n---\n\n# Page\n"
    assert export._render_page("knowledge/page.md", text) == "---\ntitle: Page\n---\n\n# Page\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "# Page\n\n<!-- kb-section: ttl=30 -->\n\nText.\n",
            "# Page\n\n\nText.\n",
        ),
        (
            "# Page\n\n<!-- kb-section: sources=old;\nverified=2026-01-01 -->\n\nText.\n",
            "# Page\n\n\nText.\n",
        ),
        (
            "# Page\n\n```md\n<!-- kb-section: sources=example -->\n```\n",
            "# Page\n\n```md\n<!-- kb-section: sources=example -->\n```\n",
        ),
        (
            "# Page\r\n\r\n<!-- kb-section: ttl=5 -->\r\n\r\nText.\r\n",
            "# Page\n\n\nText.\n",
        ),
        (
            "# Page\n\n- Example\n\n  ```md\n  <!-- kb-section: ttl=5 -->\n  ```\n",
            "# Page\n\n- Example\n\n  ```md\n  <!-- kb-section: ttl=5 -->\n  ```\n",
        ),
        (
            "# Page\n\n    <!-- kb-section: ttl=5 -->\n",
            "# Page\n\n    <!-- kb-section: ttl=5 -->\n",
        ),
        (
            "# Page\n\nPress the ` key.\n\n## Section\n<!-- kb-section: ttl=5 -->\n\nRun `ls`.\n",
            "# Page\n\nPress the ` key.\n\n## Section\n\nRun `ls`.\n",
        ),
        (
            "# Page\n\n## Section\n<!-- kb-section: ttl=5; sources=old` -->\n\nRun `ls`.\n",
            "# Page\n\n## Section\n\nRun `ls`.\n",
        ),
        (
            "# Page\n\n## Section\n\nRun `ls`.\n\n<!-- kb-section: ttl=5 -->\n",
            "# Page\n\n## Section\n\nRun `ls`.\n",
        ),
        (
            "# Page\n\n<!-- kb-section: ttl=5 --> trailing\n",
            "# Page\n\n<!-- kb-section: ttl=5 --> trailing\n",
        ),
    ],
    ids=[
        "single-line",
        "multi-line",
        "fenced-code",
        "crlf",
        "fence-nested-in-list",
        "indented-code",
        "stray-backtick-before-marker",
        "unclosed-backtick-on-marker-line",
        "closed-span-before-marker",
        "malformed-trailing-text",
    ],
)
def test_strips_section_markers_with_the_existing_parser(text: str, expected: str) -> None:
    assert export._render_page("knowledge/example.md", text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "---\ntitle: Kept\nverified: old\nttl: 60\nunknown: value\n"
            "sources: old\nconflict: true\naliases:\n  - Alias\nupdated: 2026-11-01\n---\n"
            "# Kept\n",
            "---\ntitle: Kept\nunknown: value\naliases:\n  - Alias\n"
            "updated: 2026-11-01\n---\n# Kept\n",
        ),
        ("# No front matter\n\nBody.\n", "# No front matter\n\nBody.\n"),
        (
            "\ufeff---\r\ntitle: BOM\r\nverified: old\r\nupdated: 2026-11-01\r\n---\r\n"
            "# BOM\r\n\r\nBody.\r\n",
            "---\ntitle: BOM\nupdated: 2026-11-01\n---\n# BOM\n\nBody.\n",
        ),
    ],
    ids=["deprecated-and-unknown-keys", "absent", "bom-and-crlf"],
)
def test_normalizes_front_matter_and_line_endings(text: str, expected: str) -> None:
    assert export._render_page("knowledge/page.md", text) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "See [archived](../../observations/archived/a.md#s).",
            "See archived.",
        ),
        (
            "See [archived][obs].\n\n[obs]: ../../observations/archived/a.md#s",
            "See archived.\n\n[obs]: ../../observations/archived/a.md#s",
        ),
        (
            "- Nested [**claim**](../../questions/open/q.md)\n\n"
            "| Claim | Evidence |\n|---|---|\n"
            "| [one](../../transcripts/a.jsonl) | stays plain |",
            "- Nested **claim**\n\n| Claim | Evidence |\n|---|---|\n| one | stays plain |",
        ),
        (
            "`[code](../../observations/a.md)`\n\n"
            "```md\n[example](../../questions/open/q.md)\n```\n\n"
            "[web](https://example.invalid/page)",
            "`[code](../../observations/a.md)`\n\n"
            "```md\n[example](../../questions/open/q.md)\n```\n\n"
            "[web](https://example.invalid/page)",
        ),
        (
            "[source](../../sources/record.md#section) and [page](../other.md).",
            "[source](../../sources/record.md#section) and [page](../other.md).",
        ),
    ],
    ids=["inline", "reference", "nested-list-and-table", "code-and-web", "kept-links"],
)
def test_unlinks_local_targets_outside_the_exported_tree(body: str, expected: str) -> None:
    text = f"# Page\n\n{body}\n"
    assert export._render_page("knowledge/area/page.md", text) == f"# Page\n\n{expected}\n"


@pytest.mark.parametrize(
    "separator",
    ["\u2028", "\u2029", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85"],
    ids=[
        "line-separator",
        "paragraph-separator",
        "vertical-tab",
        "form-feed",
        "file-separator",
        "group-separator",
        "record-separator",
        "next-line",
    ],
)
def test_export_positions_split_only_on_lf(separator: str, tmp_path: Path) -> None:
    path = "knowledge/page.md"
    text = (
        f"# Main{separator} title\n\n"
        f"Body{separator} text [outside](../../questions/open/q.md). Claim{separator}.[^one]\n\n"
        f"## Head{separator}ing\n\n"
        f"[^one]: See{separator} `observations/archived/missing.md#s`\n"
    )
    rendered = export._render_page(path, text)
    page = tmp_path / path
    page.parent.mkdir(parents=True)
    page.write_text(rendered, encoding="utf-8")
    documents = {path: model.parse(path, rendered)}
    conflict = export.Conflict("questions/open/q.md", "Question", f"{path}#heading", ())

    export._write_conflict_notices(tmp_path, documents, [conflict])
    output = page.read_text(encoding="utf-8")

    assert f"Body{separator} text outside. Claim{separator}.[^one]" in output
    assert f"[^one]: See{separator} observations/archived/missing.md#s" in output
    assert f"## Head{separator}ing\n> [!warning]" in output


@pytest.mark.parametrize(
    ("definition", "expected"),
    [
        (
            "[^one]: `observations/archived/archived.md#s` (including a still-pending copy).",
            "[^one]: observations/archived/archived.md#s (including a still-pending copy).",
        ),
        (
            "[^one]: See `\nobservations/archived/missing.md#s`",
            "[^one]: See observations/archived/missing.md#s",
        ),
        (
            "[^one]: See `observations/2026/\n    a.md` and more",
            "[^one]: See observations/2026/ a.md and more",
        ),
        (
            "[^one]: See `observations/2026/\n\ta.md` and more",
            "[^one]: See observations/2026/ a.md and more",
        ),
        (
            "[^one]: See `observations/archived/a.md`",
            "[^one]: See observations/archived/a.md",
        ),
        (
            "[^one]: `observations/a.md`, then `observations/2026/\n    b.md`.",
            "[^one]: observations/a.md, then observations/2026/ b.md.",
        ),
    ],
    ids=[
        "single-line",
        "span-starts-on-next-line",
        "four-space-continuation",
        "tab-continuation",
        "ends-at-end-of-line",
        "two-locators-one-multiline",
    ],
)
def test_observation_locators_are_plain_only_inside_footnote_definitions(
    definition: str, expected: str
) -> None:
    text = (
        "# Page\n\nInline `observations/archived/outside.md#1` stays.\n\n"
        "Claim.[^one] Record.[^two] Alex.[^three]\n\n"
        f"{definition}\n"
        "[^two]: [record](../../sources/record.md#history).\n"
        "[^three]: Alex, 2026-11-30\n"
    )

    output = export._render_page("knowledge/area/page.md", text)

    assert "Inline `observations/archived/outside.md#1` stays." in output
    assert expected in output.splitlines()
    assert "[^two]: [record](../../sources/record.md#history)." in output
    assert "[^three]: Alex, 2026-11-30" in output


def test_conflict_callouts_resolve_duplicate_anchors_and_keep_stable_order(
    tmp_path: Path,
) -> None:
    output = tmp_path / "tree"
    page_path = "knowledge/area/page.md"
    page = output / page_path
    page.parent.mkdir(parents=True)
    page.write_text(
        "---\ntitle: Page\n---\n# Page\n\n"
        "## Same\n\nFirst.\n\n## Same\n\nSecond.\n\n## Same\n\nThird.\n",
        encoding="utf-8",
    )
    documents = {page_path: model.parse(page_path, page.read_text(encoding="utf-8"))}
    conflicts = [
        export.Conflict(
            "questions/open/a.md",
            "Later question",
            f"{page_path}#same-1",
            (Claim("Later claim", "Alex, 2026-11-30"),),
        ),
        export.Conflict(
            "questions/open/b.md",
            "First question",
            f"{page_path}#same-1",
            (Claim("First claim", "sources/record.md#1"),),
        ),
        export.Conflict(
            "questions/open/c.md",
            "H1 question",
            f"{page_path}#page",
            (),
        ),
        export.Conflict(
            "questions/open/d.md",
            "Third duplicate question",
            f"{page_path}#same-2",
            (),
        ),
        export.Conflict(
            "questions/open/e.md",
            "Stale question",
            f"{page_path}#gone",
            (Claim("Stale claim", "observations/archived/a.md#1"),),
        ),
    ]

    export._write_conflict_notices(output, documents, conflicts)
    rendered = page.read_text(encoding="utf-8")
    first_heading = rendered.index("# Page")
    second_heading = rendered.index("## Same")
    duplicate_heading = rendered.index("## Same", second_heading + 1)
    third_heading = rendered.index("## Same", duplicate_heading + 1)
    anchors = locators.heading_anchors(documents[page_path])
    assert "same-1" in anchors.values() and "same-2" in anchors.values()
    assert rendered.index("> [!warning] Disputed: H1 question") == first_heading + len("# Page") + 1
    assert (
        rendered.index("> [!warning] Disputed: Later question")
        == duplicate_heading + len("## Same") + 1
    )
    assert rendered.index("> [!warning] Disputed: First question") > rendered.index(
        "> [!warning] Disputed: Later question"
    )
    assert rendered.index("> [!warning] Disputed: Third duplicate question") == (
        third_heading + len("## Same") + 1
    )
    assert r"> - First claim — [sources/record.md\#1](../../sources/record.md#1)" in rendered
    assert "> - Later claim — Alex, 2026-11-30" in rendered
    assert "> [!warning] Disputed: Stale question" not in rendered
    assert rendered.count("> [!warning]") == 4


def test_disputed_page_includes_stale_targets_and_claim_sources() -> None:
    page = model.parse("knowledge/page.md", "# Page\n\n## Existing\n")
    conflicts = [
        export.Conflict(
            "questions/open/stale.md",
            "Old target",
            "knowledge/page.md#removed",
            (Claim("Claim", "observations/archived/old.md#1"),),
        ),
        export.Conflict(
            "questions/open/live.md",
            "Live target",
            "knowledge/page.md#existing",
            (Claim("Fact", "sources/fact.md"),),
        ),
    ]

    result = export._disputed_page(conflicts, {page.path: page})

    assert r"Target: knowledge/page.md\#removed" in result
    assert r"Target: [knowledge/page.md\#existing](knowledge/page.md#existing)" in result
    assert r"- Claim — observations/archived/old.md\#1" in result
    assert r"- Fact — [sources/fact.md](sources/fact.md)" in result


@pytest.mark.parametrize(
    ("claim_text", "rendered"),
    [(" 1. x", r" 1\. x"), ("\t- x", "\t\\- x")],
    ids=["indented-ordered-list", "tabbed-unordered-list"],
)
def test_claim_list_markers_after_whitespace_are_escaped(claim_text: str, rendered: str) -> None:
    conflict = export.Conflict(
        "questions/open/list.md",
        "Question",
        "knowledge/page.md#section",
        (Claim(claim_text, "Alex, 2026-11-30"),),
    )

    callout = export._callout_lines(conflict, "knowledge/page.md")
    disputed = export._disputed_page([conflict], {})

    expected = f"{rendered} — Alex, 2026-11-30"
    assert callout == ["> [!warning] Disputed: Question", f"> - {expected}"]
    assert f"- {expected}" in disputed.splitlines()


@pytest.mark.parametrize(
    "target",
    [
        "knowledge/page.md",
        "knowledge/page.md#top",
        "knowledge/page.md#title",
    ],
    ids=["page-only", "top", "title"],
)
def test_page_top_conflicts_resolve_and_call_out_after_the_h1(tmp_path: Path, target: str) -> None:
    output = tmp_path / "tree"
    page_path = "knowledge/page.md"
    page = output / page_path
    page.parent.mkdir(parents=True)
    page.write_text(
        "---\ntitle: Page\n---\n# Page\n\nLead paragraph.\n\n## Details\n",
        encoding="utf-8",
    )
    documents = {page_path: model.parse(page_path, page.read_text(encoding="utf-8"))}
    conflict = export.Conflict("questions/open/top.md", "Question", target, ())

    export._write_conflict_notices(output, documents, [conflict])
    disputed = export._disputed_page([conflict], documents)
    rendered = page.read_text(encoding="utf-8")

    assert "> [!warning] Disputed: Question" in rendered
    assert rendered.index("> [!warning]") < rendered.index("Lead paragraph.")
    assert export._target_resolves(locators.parse_locator(target), documents)
    assert "](knowledge/page.md)" in disputed


def test_page_top_conflict_without_h1_goes_before_page_content(tmp_path: Path) -> None:
    output = tmp_path / "tree"
    page_path = "knowledge/page.md"
    page = output / page_path
    page.parent.mkdir(parents=True)
    page.write_text("---\ntitle: Page\n---\n\nLead paragraph.\n", encoding="utf-8")
    documents = {page_path: model.parse(page_path, page.read_text(encoding="utf-8"))}
    conflict = export.Conflict("questions/open/top.md", "Question", page_path, ())

    export._write_conflict_notices(output, documents, [conflict])

    rendered = page.read_text(encoding="utf-8")
    assert rendered.index("> [!warning]") < rendered.index("Lead paragraph.")


def test_page_top_conflict_precedes_body_when_h1_is_not_the_first_block(tmp_path: Path) -> None:
    output = tmp_path / "tree"
    page_path = "knowledge/page.md"
    page = output / page_path
    page.parent.mkdir(parents=True)
    page.write_text(
        "---\ntitle: Page\n---\n\nLead paragraph.\n\n# Page\n",
        encoding="utf-8",
    )
    documents = {page_path: model.parse(page_path, page.read_text(encoding="utf-8"))}
    conflict = export.Conflict("questions/open/top.md", "Question", page_path, ())

    export._write_conflict_notices(output, documents, [conflict])

    rendered = page.read_text(encoding="utf-8")
    assert rendered.index("> [!warning]") < rendered.index("Lead paragraph.")
    assert rendered.index("Lead paragraph.") < rendered.index("# Page")


@pytest.mark.parametrize(
    ("target", "expected_href"),
    [
        ("knowledge/page.md#1", "knowledge/page.md#section-title"),
        ("knowledge/page.md#section-title", "knowledge/page.md#section-title"),
    ],
    ids=["numbered-fragment", "heading-fragment"],
)
def test_disputed_links_use_the_heading_anchor(target: str, expected_href: str) -> None:
    page = model.parse("knowledge/page.md", "---\ntitle: Page\n---\n# Page\n\n## Section title\n")
    conflict = export.Conflict("questions/open/q.md", "Dispute", target, ())

    result = export._disputed_page([conflict], {page.path: page})

    assert f"]({expected_href})" in result


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("*emphasis*", r"\*emphasis\*"),
        ("_emphasis_", r"\_emphasis\_"),
        ("`code`", r"\`code\`"),
        ("<tag>", "&lt;tag&gt;"),
        ("> raw", "&gt; raw"),
        ("A & B", "A &amp; B"),
        ("# heading", r"\# heading"),
        ("[label] | (path)", r"\[label\] \| (path)"),
        (r"back\\slash", r"back\\\\slash"),
        ("Berd's Non-Root", "Berd's Non-Root"),
        ("(Concord)", "(Concord)"),
        ("!important", r"\!important"),
        ("~strike~", r"\~strike\~"),
        ("- list item", r"\- list item"),
        ("+ list item", r"\+ list item"),
        ("3. list item", r"3\. list item"),
        ("4) list item", r"4\) list item"),
    ],
    ids=[
        "asterisks",
        "underscores",
        "backticks",
        "html-tags",
        "html-blockquote",
        "ampersand",
        "hash",
        "links",
        "backslash",
        "apostrophe-and-hyphen",
        "parentheses",
        "leading-exclamation",
        "tildes",
        "leading-dash",
        "leading-plus",
        "leading-ordered-period",
        "leading-ordered-paren",
    ],
)
def test_generated_prose_escapes_markdown_and_html(value: str, expected: str) -> None:
    assert export._plain_text(value) == expected


def test_generated_pages_have_title_front_matter(tmp_path: Path) -> None:
    documents = {
        "knowledge/page.md": model.parse(
            "knowledge/page.md", '---\ntitle: "*Page*"\n---\n# *Page*\n'
        )
    }
    output = tmp_path / "tree"

    export._write_indexes(output, documents)

    root_index = (output / "index.md").read_text(encoding="utf-8")
    area_index = (output / "knowledge/index.md").read_text(encoding="utf-8")
    recent = export._recent_page([], {})
    disputed = export._disputed_page([], {})
    assert root_index.startswith('---\ntitle: "Knowledge base"\n---\n')
    assert area_index.startswith('---\ntitle: "Knowledge"\n---\n')
    assert recent.startswith('---\ntitle: "Recent changes"\n---\n')
    assert disputed.startswith('---\ntitle: "Disputed"\n---\n')
    assert r"[\*Page\*](page.md)" in area_index


@pytest.mark.parametrize(
    ("area", "paths", "expected"),
    [
        ("knowledge/infra", {"knowledge/infra/page.md"}, "knowledge/infra/index.md"),
        (
            "knowledge/infra",
            {"knowledge/infra/index.md", "knowledge/infra/page.md"},
            "knowledge/infra/index.generated.md",
        ),
        (
            "knowledge/infra",
            {
                "knowledge/infra/index.md",
                "knowledge/infra/index.generated.md",
                "knowledge/infra/page.md",
            },
            "knowledge/infra/index.generated-2.md",
        ),
    ],
    ids=["free-name", "real-index", "fallback-name-also-real"],
)
def test_area_index_does_not_clobber_a_real_page(area: str, paths: set[str], expected: str) -> None:
    assert export._area_index_path(area, paths) == expected


def test_writes_root_and_area_indexes_with_relative_page_links(tmp_path: Path) -> None:
    output = tmp_path / "tree"
    source_index = "---\ntitle: Real index\n---\n# Real index\n"
    pages = {
        "knowledge/index.md": model.parse("knowledge/index.md", source_index),
        "knowledge/infra/page.md": model.parse(
            "knowledge/infra/page.md", "---\ntitle: Infra page\n---\n# Infra page\n"
        ),
        "sources/record.md": model.parse(
            "sources/record.md", "---\ntitle: Source record\n---\n# Source record\n"
        ),
    }
    (output / "knowledge").mkdir(parents=True)
    (output / "knowledge/index.md").write_text(source_index, encoding="utf-8")

    export._write_indexes(output, pages)

    root_index = (output / "index.md").read_text(encoding="utf-8")
    knowledge_index = (output / "knowledge/index.generated.md").read_text(encoding="utf-8")
    nested_index = (output / "knowledge/infra/index.md").read_text(encoding="utf-8")
    assert "[Knowledge](knowledge/index.generated.md)" in root_index
    assert "[Sources](sources/index.md)" in root_index
    assert "[infra](infra/index.md)" in knowledge_index
    assert "[Infra page](page.md)" in nested_index
    assert (
        (output / "knowledge/infra/index.md")
        .read_text(encoding="utf-8")
        .startswith('---\ntitle: "Infra"\n---\n')
    )
    assert (output / "sources/index.md").is_file()
    assert (output / "knowledge/index.md").read_text(encoding="utf-8") == source_index


def test_recent_page_groups_pages_under_the_commit_and_leaves_deleted_paths_unlinked() -> None:
    current = model.parse(
        "knowledge/current.md", "---\ntitle: Current page title\n---\n# Current page title\n"
    )
    changes = [
        export.RecentCommit(
            "2026-11-30",
            "Update *page* <b>&",
            (
                export.Change("knowledge/current.md", False),
                export.Change("knowledge/deleted.md", True),
            ),
        ),
    ]

    rendered = export._recent_page(changes, {current.path: current})

    assert r"- 2026-11-30 — Update \*page\* &lt;b&gt;&amp;" in rendered
    assert "  - [Current page title](knowledge/current.md)" in rendered
    deleted = next(line for line in rendered.splitlines() if "deleted.md" in line)
    assert deleted == "  - knowledge/deleted.md"


@pytest.mark.parametrize(
    ("target_kind", "is_copied"),
    [
        ("knowledge", True),
        ("sources", True),
        ("observations", False),
        ("questions", False),
        ("outside", False),
        ("directory", False),
        ("dangling", False),
        ("chain", True),
        ("chain-outside", False),
    ],
    ids=[
        "knowledge-target",
        "sources-target",
        "observation-target",
        "question-target",
        "outside-target",
        "directory-link",
        "dangling-link",
        "symlink-chain",
        "symlink-chain-to-observation",
    ],
)
def test_content_symlinks_are_limited_to_exported_areas(
    tmp_path: Path, target_kind: str, is_copied: bool
) -> None:
    root = tmp_path / "content"
    knowledge = root / "knowledge"
    sources = root / "sources"
    assets = knowledge / "assets"
    assets.mkdir(parents=True)
    sources.mkdir()
    (root / "observations" / "archived").mkdir(parents=True)
    (root / "questions" / "open").mkdir(parents=True)
    target = {
        "knowledge": knowledge / "target.md",
        "sources": sources / "target.md",
        "observations": root / "observations/archived/target.md",
        "questions": root / "questions/open/target.md",
        "outside": tmp_path / "outside.md",
        "directory": knowledge / "target-directory",
        "dangling": knowledge / "missing.md",
        "chain": knowledge / "target.md",
        "chain-outside": root / "observations/archived/target.md",
    }[target_kind]
    if target_kind == "directory":
        target.mkdir()
        (target / "nested.md").write_text("Nested page.\n", encoding="utf-8")
    elif target_kind != "dangling":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("Target page.\n", encoding="utf-8")

    linked = assets / "linked.md"
    if target_kind in {"chain", "chain-outside"}:
        (assets / "chain.md").symlink_to(target)
        linked.symlink_to(assets / "chain.md")
    else:
        linked.symlink_to(target)
    if target_kind == "directory":
        directory_link = assets / "linked-directory"
        directory_link.symlink_to(target, target_is_directory=True)
        linked.unlink()
        linked = directory_link

    skipped: list[tuple[str, str]] = []
    output = tmp_path / "tree"
    documents = export._copy_content(root, output, skipped)

    assert ("knowledge/assets/linked.md" in documents) is is_copied
    if target_kind == "directory":
        assert not (output / "knowledge/assets/linked-directory").exists()
        assert ("knowledge/assets/linked-directory", "a directory") in skipped
    else:
        assert any(path == "knowledge/assets/linked.md" for path, _ in skipped) is (not is_copied)
        if target_kind == "dangling":
            assert ("knowledge/assets/linked.md", "dangling") in skipped
        elif target_kind in {"observations", "questions", "outside", "chain-outside"}:
            assert ("knowledge/assets/linked.md", "outside the exported areas") in skipped
        assert (output / "knowledge/assets/linked.md").exists() is is_copied


def test_read_file_rechecks_that_the_resolved_target_is_in_an_exported_area(
    tmp_path: Path,
) -> None:
    root = tmp_path / "content"
    (root / "knowledge").mkdir(parents=True)
    (root / "sources").mkdir()
    outside = root / "observations" / "archived" / "outside.md"
    outside.parent.mkdir(parents=True)
    outside.write_text("Outside.\n", encoding="utf-8")

    with pytest.raises(OSError, match="outside the permitted content areas"):
        export._read_file(outside, root, export.AREAS)


def test_export_protects_the_common_git_directory_of_a_linked_worktree(tmp_path: Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    environment = {
        **os.environ,
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }

    def run_git(directory: Path, *arguments: str) -> None:
        subprocess.run(
            ["git", *arguments],
            cwd=directory,
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        )

    run_git(main, "init", "-q", "-b", "main")
    run_git(main, "config", "user.name", "Test Author")
    run_git(main, "config", "user.email", "author@example.invalid")
    (main / "knowledge").mkdir()
    (main / "sources").mkdir()
    (main / "knowledge/page.md").write_text("# Page\n", encoding="utf-8")
    (main / "sources/source.md").write_text("# Source\n", encoding="utf-8")
    run_git(main, "add", "--all")
    run_git(main, "commit", "-q", "-m", "Add content")
    linked = tmp_path / "linked"
    run_git(main, "worktree", "add", "-q", "--detach", str(linked), "HEAD")
    output = main / ".git" / "kbout"

    with pytest.raises(KbError, match="overlaps a protected directory"):
        export.build(output, linked, None, force=False)

    assert not output.exists()


def test_copies_non_markdown_files_byte_for_byte(tmp_path: Path) -> None:
    root = tmp_path / "content"
    (root / "knowledge").mkdir(parents=True)
    (root / "sources").mkdir()
    payload = b"\x00\xff\x10image bytes\r\n"
    (root / "knowledge" / "image.bin").write_bytes(payload)

    export._copy_content(root, tmp_path / "tree")

    assert (tmp_path / "tree/knowledge/image.bin").read_bytes() == payload


@pytest.mark.parametrize(
    ("destination_kind", "refused"),
    [
        ("slash", True),
        ("home-equal", True),
        ("home-inside", False),
        ("home-contains", True),
        ("content-equal", True),
        ("content-inside", True),
        ("content-contains", True),
        ("configured-equal", True),
        ("configured-inside", True),
        ("configured-contains", True),
        ("git-equal", True),
        ("git-inside", True),
        ("git-contains", True),
    ],
)
def test_protects_unsafe_destinations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    destination_kind: str,
    refused: bool,
) -> None:
    home = tmp_path / "home-root" / "home"
    root = tmp_path / "content-container" / "content"
    configured = tmp_path / "configured-container" / "configured-content"
    git_directory = tmp_path / "git-container" / "bare.git"
    for directory in (home, root, configured, git_directory):
        directory.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    destinations = {
        "slash": Path("/"),
        "home-equal": home,
        "home-inside": home / "export",
        "home-contains": home.parent,
        "content-equal": root,
        "content-inside": root / "export",
        "content-contains": root.parent,
        "configured-equal": configured,
        "configured-inside": configured / "export",
        "configured-contains": configured.parent,
        "git-equal": git_directory,
        "git-inside": git_directory / "export",
        "git-contains": git_directory.parent,
    }

    if refused:
        with pytest.raises(KbError, match=r"refusing unsafe|overlaps a protected directory"):
            export._validate_destination(
                destinations[destination_kind].resolve(),
                root.resolve(),
                git_directory.resolve(),
                (configured.resolve(),),
            )
    else:
        export._validate_destination(
            destinations[destination_kind].resolve(),
            root.resolve(),
            git_directory.resolve(),
            (configured.resolve(),),
        )


@pytest.mark.parametrize(
    ("marker", "force", "expected_error"),
    [
        (None, False, "not empty"),
        (None, True, "without a valid"),
        ("wrong", True, "without a valid"),
        ("kb export tree\n", True, "without a valid"),
        ("symlink", True, "without a valid"),
        ("directory", True, "without a valid"),
        ("inventory", False, "not empty"),
        ("inventory", True, None),
    ],
    ids=[
        "missing-without-force",
        "missing-with-force",
        "invalid-marker",
        "old-marker-without-inventory",
        "symlink-marker",
        "directory-marker",
        "valid-without-force",
        "valid-with-force",
    ],
)
def test_force_requires_the_export_marker(
    tmp_path: Path, marker: str | None, force: bool, expected_error: str | None
) -> None:
    output = tmp_path / "occupied"
    output.mkdir()
    (output / "keep.txt").write_text("keep", encoding="utf-8")
    if marker == "symlink":
        target = tmp_path / "marker-target"
        target.write_text(json.dumps(export._inventory(output)), encoding="utf-8")
        (output / export.EXPORT_MARKER).symlink_to(target)
    elif marker == "directory":
        (output / export.EXPORT_MARKER).mkdir()
    elif marker == "inventory":
        (output / export.EXPORT_MARKER).write_text(
            json.dumps(export._inventory(output)), encoding="utf-8"
        )
    elif marker is not None:
        (output / export.EXPORT_MARKER).write_text(marker, encoding="utf-8")

    if expected_error is None:
        export._validate_existing_output(output, force)
    else:
        with pytest.raises(KbError, match=expected_error):
            export._validate_existing_output(output, force)
    assert (output / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_replace_output_rechecks_the_moved_tree_and_restores_an_invalid_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "site"
    output.mkdir()
    (output / "old.txt").write_text("old", encoding="utf-8")
    marker = json.dumps(export._inventory(output))
    (output / export.EXPORT_MARKER).write_text(marker, encoding="utf-8")
    original = tmp_path / "original"
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / "keep.txt").write_text("keep", encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "new.txt").write_text("new", encoding="utf-8")
    validate = export._validate_existing_output

    def replace_after_validation(path: Path, force: bool) -> None:
        validate(path, force)
        if path == output:
            path.rename(original)
            replacement.rename(path)

    monkeypatch.setattr(export, "_validate_existing_output", replace_after_validation)

    with pytest.raises(KbError, match="without a valid"):
        export._replace_output(staging, output, force=True)

    assert (output / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert (original / export.EXPORT_MARKER).read_text(encoding="utf-8") == marker
    assert (staging / "new.txt").read_text(encoding="utf-8") == "new"


@pytest.mark.parametrize("failure", ["interrupt", "recreated-output"])
def test_replace_output_restores_the_old_tree_after_install_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
) -> None:
    output = tmp_path / "site"
    output.mkdir()
    (output / "old.txt").write_text("old", encoding="utf-8")
    marker = json.dumps(export._inventory(output))
    (output / export.EXPORT_MARKER).write_text(marker, encoding="utf-8")
    temporary = tmp_path / "temporary"
    staging = temporary / "tree"
    staging.mkdir(parents=True)
    (staging / "new.txt").write_text("new", encoding="utf-8")
    rename = Path.rename

    def fail_install(path: Path, destination: Path) -> Path:
        if path == staging and destination == output:
            backups = list(tmp_path.glob("kb-export-previous-*"))
            assert len(backups) == 1
            assert (backups[0] / "old.txt").read_text(encoding="utf-8") == "old"
            assert not list(temporary.glob("previous"))
            if failure == "recreated-output":
                output.mkdir()
                (output / "other.txt").write_text("other", encoding="utf-8")
                raise OSError("destination appeared during replacement")
            raise KeyboardInterrupt
        return rename(path, destination)

    monkeypatch.setattr(Path, "rename", fail_install)
    error = OSError if failure == "recreated-output" else KeyboardInterrupt
    with pytest.raises(error):
        export._replace_output(staging, output, force=True)

    assert (staging / "new.txt").read_text(encoding="utf-8") == "new"
    if failure == "recreated-output":
        # The directory that appeared at DIR is never deleted; the old export is kept aside.
        assert (output / "other.txt").read_text(encoding="utf-8") == "other"
        (backup,) = tmp_path.glob("kb-export-previous-*")
        assert (backup / "old.txt").read_text(encoding="utf-8") == "old"
        assert f"previous export kept at {backup}" in capsys.readouterr().err
        return
    assert (output / "old.txt").read_text(encoding="utf-8") == "old"
    assert (output / export.EXPORT_MARKER).read_text(encoding="utf-8") == marker
    assert not list(tmp_path.glob("kb-export-previous-*"))


def test_recent_changes_group_merge_pages_and_bound_the_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = (
        "\x1emerge\x002026-11-08\x00Merge side content\x00\nA\0knowledge/merged.md\0"
        "\x1echange\x002026-11-07\x00Update two pages\x00\nM\0knowledge/a.md\0"
        "M\0knowledge/b.md\0"
    )
    recorded: dict[str, object] = {}

    def run(
        root: Path,
        *words: str,
        optional_locks: bool = True,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        recorded["words"] = words
        return subprocess.CompletedProcess(words, 0, log, "")

    monkeypatch.setattr(git, "run", run)
    target_commit = "a" * 40
    commits = export._recent_changes(Path("/content"), Path("/git"), {}, commit_id=target_commit)

    assert [commit.subject for commit in commits] == ["Merge side content", "Update two pages"]
    assert [page.path for page in commits[0].pages] == ["knowledge/merged.md"]
    assert [page.path for page in commits[1].pages] == ["knowledge/a.md", "knowledge/b.md"]
    words = recorded["words"]
    assert isinstance(words, tuple)
    assert "--first-parent" in words
    assert "--diff-merges=first-parent" not in words
    assert "--max-count=100" in words
    assert target_commit in words
    assert ":(top,glob)knowledge/**/*.md" in words
    assert ":(top,glob)sources/**/*.md" in words


def test_recent_changes_stop_after_one_hundred_page_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = "".join(
        f"\x1ecommit{index}\x002026-11-{index % 28 + 1:02}\x00Change {index}\x00"
        f"\nM\0knowledge/page-{index}.md\0"
        for index in range(101)
    )

    monkeypatch.setattr(
        git,
        "run",
        lambda root, *words, optional_locks=True, input_text=None: subprocess.CompletedProcess(
            words, 0, log, ""
        ),
    )
    commits = export._recent_changes(Path("/content"), Path("/git"), {})

    assert len(commits) == 100
    assert commits[0].pages[0].path == "knowledge/page-0.md"
    assert commits[-1].pages[0].path == "knowledge/page-99.md"
