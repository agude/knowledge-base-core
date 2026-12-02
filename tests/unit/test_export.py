"""Tests for the site export transformations and generated content."""

from pathlib import Path

import pytest

from kb import export, locators, model
from kb.errors import KbError
from kb.question import Claim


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
            "# Page\n\n```md\n<!-- kb-section: sources=example -->\n```\n\n"
            "Inline `<!-- kb-section: ttl=1 -->` stays.\n",
            "# Page\n\n```md\n<!-- kb-section: sources=example -->\n```\n\n"
            "Inline `<!-- kb-section: ttl=1 -->` stays.\n",
        ),
    ],
    ids=["single-line", "multi-line", "fenced-and-inline-code"],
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


def test_observation_locators_are_plain_only_inside_footnote_definitions() -> None:
    text = (
        "# Page\n\nInline `observations/archived/outside.md#1` stays.\n\n"
        "Claim.[^one] Record.[^two] Alex.[^three]\n\n"
        "[^one]: `observations/archived/archived.md#s` (including a still-pending copy).\n"
        "[^two]: [record](../../sources/record.md#history).\n"
        "[^three]: Alex, 2026-11-30\n"
    )

    output = export._render_page("knowledge/area/page.md", text)

    assert "Inline `observations/archived/outside.md#1` stays." in output
    assert "[^one]: observations/archived/archived.md#s" in output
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
    assert "> - First claim — [sources/record.md#1](../../sources/record.md#1)" in rendered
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

    assert "Target: knowledge/page.md#removed" in result
    assert "Target: [knowledge/page.md#existing](knowledge/page.md#existing)" in result
    assert "- Claim — observations/archived/old.md#1" in result
    assert "- Fact — [sources/fact.md](sources/fact.md)" in result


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
    assert (output / "sources/index.md").is_file()
    assert (output / "knowledge/index.md").read_text(encoding="utf-8") == source_index


def test_recent_page_uses_current_titles_and_leaves_deleted_pages_unlinked() -> None:
    current = model.parse(
        "knowledge/current.md", "---\ntitle: Current page title\n---\n# Current page title\n"
    )
    changes = [
        export.Change("knowledge/current.md", "2026-11-30", "Update page", False),
        export.Change("knowledge/deleted.md", "2026-11-29", "Delete page", True),
    ]

    rendered = export._recent_page(changes, {current.path: current})

    assert "- 2026-11-30 — [Current page title](knowledge/current.md) — Update page" in rendered
    deleted = next(line for line in rendered.splitlines() if "deleted.md" in line)
    assert deleted == "- 2026-11-29 — knowledge/deleted.md — Delete page"


def test_copies_non_markdown_bytes_and_dereferences_internal_file_symlinks(
    tmp_path: Path,
) -> None:
    root = tmp_path / "content"
    (root / "knowledge" / "assets").mkdir(parents=True)
    (root / "sources").mkdir()
    payload = b"\x00\xff\x10image bytes\r\n"
    (root / "knowledge" / "assets" / "image.bin").write_bytes(payload)
    (root / "knowledge" / "assets" / "page.md").write_text("# Page\n", encoding="utf-8")
    linked = root / "knowledge" / "assets" / "linked.md"
    linked.symlink_to(root / "knowledge" / "assets" / "page.md")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"external")
    (root / "knowledge" / "assets" / "outside.bin").symlink_to(outside)

    documents = export._copy_content(root, tmp_path / "tree")

    assert set(documents) == {
        "knowledge/assets/linked.md",
        "knowledge/assets/page.md",
    }
    assert (tmp_path / "tree/knowledge/assets/image.bin").read_bytes() == payload
    assert (tmp_path / "tree/knowledge/assets/linked.md").read_text(encoding="utf-8") == "# Page\n"
    assert not (tmp_path / "tree/knowledge/assets/outside.bin").exists()


@pytest.mark.parametrize(
    "destination_kind",
    ["content-root", "inside-content", "contains-content", "git-directory", "root", "home"],
)
def test_refuses_unsafe_destinations(tmp_path: Path, destination_kind: str) -> None:
    root = tmp_path / "content"
    git_directory = tmp_path / "bare.git"
    root.mkdir()
    git_directory.mkdir()
    destinations = {
        "content-root": root,
        "inside-content": root / "export",
        "contains-content": tmp_path,
        "git-directory": git_directory,
        "root": Path("/"),
        "home": Path.home(),
    }

    with pytest.raises(KbError, match=r"refusing unsafe|outside the content root|outside the Git"):
        export._validate_destination(
            destinations[destination_kind].resolve(), root.resolve(), git_directory.resolve()
        )


def test_parses_recent_changes_with_renames_and_deletions() -> None:
    log = (
        "\x1ecommit\x002026-12-01\x00Rename page\x00\x00\nR100\x00"
        "knowledge/old.md\x00knowledge/new.md\x00"
        "\x1ecommit2\x002026-11-30\x00Delete page\x00\nD\x00knowledge/gone.md\n"
    )

    parsed = export._parse_log(log)

    assert parsed[0].paths == (("R100", "knowledge/new.md"),)
    assert parsed[1].paths == (("D", "knowledge/gone.md"),)


def test_recent_changes_are_limited_to_the_newest_one_hundred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commits = "".join(
        f"\x1ecommit{index}\x002026-11-{index % 28 + 1:02}\x00Change {index}\x00"
        f"\x00\nM\x00knowledge/page-{index}.md\x00"
        for index in range(101)
    )
    monkeypatch.setattr(export, "_run_git", lambda root, git_dir, arguments: commits)
    changes = export._recent_changes(Path("/content"), Path("/git"), {})

    assert len(changes) == 100
    assert changes[0].path == "knowledge/page-0.md"
    assert changes[-1].path == "knowledge/page-99.md"
