"""End-to-end tests for `kb read`."""

import pytest

from .harness import Kb

POWER_LOSS = (
    "knowledge/infra/nas.md#2 | Power loss | updated 2026-10-15\n"
    "## Power loss\n"
    "\n"
    "After a power loss, check the disks before starting Plex.\n"
)
TRANSCODING = (
    "knowledge/infra/plex.md#2 | Transcoding | updated 2026-10-01\n"
    "## Transcoding\n"
    "\n"
    "Transcoding uses a cache under /var/cache/plex.\n"
)
PLEX_FILE = (
    "knowledge/infra/plex.md | Plex | updated 2026-10-01\n"
    "knowledge/infra/plex.md#title | Plex\n"
    "knowledge/infra/plex.md#1 | Library paths\n"
    "knowledge/infra/plex.md#2 | Transcoding\n"
    "\n"
    "# Plex\n"
    "\n"
    "Plex serves the media library from the NAS.\n"
)
SECTIONS_FILE = (
    "knowledge/rules/sections-structure.md | Section Structure | updated 2026-10-20\n"
    "knowledge/rules/sections-structure.md#title | Section Structure\n"
    "knowledge/rules/sections-structure.md#1 | First section\n"
    "  knowledge/rules/sections-structure.md#1.1 | First sub\n"
    "  knowledge/rules/sections-structure.md#1.2 | Second sub\n"
    "knowledge/rules/sections-structure.md#2 | Second section\n"
    "knowledge/rules/sections-structure.md#3 | Third section\n"
    "\n"
    "# Section Structure\n"
    "\n"
    "### Early H3 before any H2\n"
    "\n"
    "This H3 belongs to the top prose, so it has no number.\n"
)


@pytest.mark.parametrize(
    ("name", "title", "status"),
    [("invalid-date.md", "Invalid date", "invalid"), ("no-date.md", "No date", "updated unknown")],
)
def test_missing_or_invalid_updated_date(kb: Kb, name: str, title: str, status: str) -> None:
    result = kb("read", f"knowledge/rules/{name}")
    assert result.returncode == 0
    assert result.stdout.splitlines()[0] == (f"knowledge/rules/{name} | {title} | {status}")


def test_section_prints_header_and_body(kb: Kb) -> None:
    result = kb("read", "knowledge/infra/nas.md#2")
    assert result.returncode == 0
    assert result.stderr == ""
    assert result.stdout == POWER_LOSS


def test_read_and_recall_show_article_updated_date_with_conflict(kb: Kb) -> None:
    article = "knowledge/legacy.md"
    (kb.content / article).write_text(
        "---\ntitle: Legacy\nupdated: 2026-11-30\nverified: 2020-01-01\nttl: domain\n"
        "conflict: unresolved\n---\n# Legacy\n\n"
        "## Lantern wiring\n<!-- kb-section: verified=2021-01-01; ttl=1 -->\n\n"
        "The lantern wiring uses copper.\n",
        encoding="utf-8",
    )
    expected = f"{article}#1 | Lantern wiring | updated 2026-11-30, conflict"

    for command in (("read", f"{article}#1"), ("recall", "lantern wiring", "--no-sessions")):
        result = kb(*command)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[0] == expected


def test_file_prints_outline_then_top_prose(kb: Kb) -> None:
    result = kb("read", "knowledge/infra/plex.md")
    assert result.returncode == 0
    assert result.stdout == PLEX_FILE


def test_read_and_recall_show_oldest_as_of_date_in_the_printed_section(kb: Kb) -> None:
    article = "knowledge/lantern.md"
    (kb.content / article).write_text(
        "---\ntitle: Lantern\nupdated: 2026-11-30\n---\n# Lantern\n"
        "Inspected as of 2026-11-29.\n"
        "## Lantern wiring\nCopper as of 2026-11-01.\n"
        "### Junction box\nSealed AS OF 2026-10-14.\n",
        encoding="utf-8",
    )
    expected = f"{article}#1 | Lantern wiring | updated 2026-11-30 | as of 2026-10-14"

    for command in (("read", f"{article}#1"), ("recall", "lantern wiring", "--no-sessions")):
        result = kb(*command)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[0] == expected

    top = kb("read", f"{article}#top")
    assert top.stdout.splitlines()[0].endswith("| as of 2026-11-29")


def test_unique_file_name_resolves_and_prints_the_canonical_path(kb: Kb) -> None:
    result = kb("read", "plex.md")
    assert result.stdout == PLEX_FILE


def test_front_matter_title_and_alias_resolve_with_sections(kb: Kb) -> None:
    path = "knowledge/siding.md"
    (kb.content / path).write_text(
        "---\ntitle: The Siding Project\naliases:\n  - 3Gen\n  - Siding Job\nupdated: 2026-11-30\n"
        "---\n# Work on the house\n\n## Open items\nOrder materials.\n",
        encoding="utf-8",
    )

    alias = kb("read", "3gen")
    assert alias.returncode == 0, alias.stderr
    assert alias.stdout == kb("read", path).stdout
    title = kb("read", "  THE\tSIDING   project#1")
    assert title.returncode == 0, title.stderr
    assert title.stdout == kb("read", f"{path}#1").stdout
    assert kb("read", "siding\tjob#open-items").stdout == (
        f"{path}#open-items | Open items | updated 2026-11-30\n## Open items\nOrder materials.\n"
    )
    heading = kb("read", "Work on the house")
    assert heading.returncode == 1
    assert heading.stdout == ""


def test_existing_path_takes_precedence_over_an_alias(kb: Kb) -> None:
    (kb.content / "knowledge" / "media.md").write_text(
        "---\ntitle: Media Projects\naliases:\n  - infra/plex.md\n---\n# Other media\n",
        encoding="utf-8",
    )

    result = kb("read", "infra/plex.md#2")

    assert result.returncode == 0
    assert result.stdout == TRANSCODING


def test_near_match_lists_five_titles_and_aliases_without_selecting_one(kb: Kb) -> None:
    path = "knowledge/siding.md"
    (kb.content / path).write_text(
        "---\ntitle: Siding Project\naliases:\n  - Siding Plan\n  - Siding Job\n---\n# Siding\n",
        encoding="utf-8",
    )

    result = kb("read", "siding projct#top")

    assert result.returncode == 1
    assert result.stdout == ""
    lines = result.stderr.splitlines()
    assert lines[:3] == [
        'kb read: no file, title, or alias matches "siding projct"',
        "Closest titles and aliases:",
        f"  Siding Project | {path}",
    ]
    assert f"  Siding Job | {path}" in lines
    assert f"  Siding Plan | {path}" in lines
    assert len(lines) == 7


def test_ambiguous_name_lists_the_matching_pages(kb: Kb) -> None:
    for path in ("knowledge/first.md", "knowledge/second.md"):
        (kb.content / path).write_text("---\naliases:\n  - 3Gen\n---\n", encoding="utf-8")

    result = kb("read", "3gen")

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        'kb read: "3gen" matches 2 pages:',
        "  3Gen | knowledge/first.md",
        "  3Gen | knowledge/second.md",
    ]


def test_knowledge_relative_path_resolves(kb: Kb) -> None:
    result = kb("read", "infra/plex.md#2")
    assert result.stdout == TRANSCODING


def test_several_locators_are_separated_by_a_blank_line(kb: Kb) -> None:
    result = kb("read", "knowledge/infra/nas.md#2", "knowledge/infra/plex.md#2")
    assert result.stdout == POWER_LOSS + "\n" + TRANSCODING


def test_title_locator_prints_the_title(kb: Kb) -> None:
    result = kb("read", "knowledge/infra/nas.md#title")
    assert result.stdout == ("knowledge/infra/nas.md#title | NAS | updated 2026-10-15\nNAS\n")


def test_top_locator_prints_prose_before_the_first_h2(kb: Kb) -> None:
    result = kb("read", "knowledge/infra/nas.md#top")
    assert result.stdout == (
        "knowledge/infra/nas.md#top | NAS | updated 2026-10-15\n"
        "# NAS\n"
        "\n"
        "The NAS runs Traefik, Syncthing, and Plex. Its disks are in one pool.\n"
    )


def test_h2_section_includes_its_h3_sections(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/sections-structure.md#1")
    lines = result.stdout.splitlines()
    assert lines[0] == (
        "knowledge/rules/sections-structure.md#1 | First section | updated 2026-10-20"
    )
    assert "### First sub" in lines
    assert "### Second sub" in lines


def test_h3_section_runs_to_the_next_h3_and_keeps_fences_and_h4(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/sections-structure.md#1.1")
    lines = result.stdout.splitlines()
    assert "```markdown" in lines
    assert "#### Deep heading" in lines
    assert "### Second sub" not in lines


def test_h3_section_prints_its_header_and_body(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/sections-structure.md#1.2")
    assert result.stdout == (
        "knowledge/rules/sections-structure.md#1.2 | Second sub | updated 2026-10-20\n"
        "### Second sub\n"
        "\n"
        "Second sub text.\n"
    )


def test_closing_hashes_are_dropped_from_the_heading(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/sections-structure.md#2")
    lines = result.stdout.splitlines()
    assert lines[0] == (
        "knowledge/rules/sections-structure.md#2 | Second section | updated 2026-10-20"
    )
    assert "## ##" in lines


def test_outline_lists_h3_under_its_h2_and_keeps_early_h3_in_top(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/sections-structure.md")
    assert result.stdout == SECTIONS_FILE


def test_quoted_title_unescapes_quotes_and_backslashes(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/frontmatter-quoted.md#title")
    assert result.stdout.splitlines()[-1] == 'Quoted "title" with a \\ backslash'


def test_first_duplicate_key_wins_and_single_quotes_unwrap(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/frontmatter-block-lists.md#title")
    assert result.stdout.splitlines()[-1] == "Single 'quoted' title"


def test_missing_front_matter_uses_the_h1_as_the_title(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/no-front-matter.md")
    assert result.stdout == (
        "knowledge/rules/no-front-matter.md | Heading Title Only | updated unknown\n"
        "knowledge/rules/no-front-matter.md#1 | Section after a rule\n"
        "\n"
        "# Heading Title Only\n"
        "\n"
        "Without front matter, the H1 stands in for the title.\n"
        "\n"
        "---\n"
        "\n"
        "title: this line is body text, not front matter\n"
    )


def test_unclosed_front_matter_is_body_text(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/unclosed-front-matter.md")
    lines = result.stdout.splitlines()
    assert lines[0] == (
        "knowledge/rules/unclosed-front-matter.md | Unclosed Front Matter | updated unknown"
    )
    assert "title: Unclosed front matter" in lines


def test_crlf_article_prints_lf_lines(kb: Kb) -> None:
    result = kb("read", "knowledge/rules/crlf-line-endings.md#1")
    assert "\r" not in result.stdout
    assert result.stdout == (
        "knowledge/rules/crlf-line-endings.md#1 | CRLF section | updated 2026-10-20\n"
        "## CRLF section\n"
        "\n"
        "Text in a CRLF section.\n"
    )


def test_observation_prints_title_without_status(kb: Kb) -> None:
    result = kb("read", "observations/archived/20260412T101500-a1b2c3d4.md")
    assert result.stdout == (
        "observations/archived/20260412T101500-a1b2c3d4.md | Traefik first on restart\n"
        "observations/archived/20260412T101500-a1b2c3d4.md#title | Traefik first on restart\n"
        "\n"
        "Traefik must come up before Syncthing when the NAS restarts.\n"
    )


def test_sources_document_reports_its_sync_date(kb: Kb) -> None:
    result = kb("read", "sources/vendor-guide.md")
    assert result.stdout.splitlines()[0] == (
        "sources/vendor-guide.md | Vendor guide: NAS firmware | source, synced 2026-09-01"
    )


def test_missing_locator_is_a_usage_error(kb: Kb) -> None:
    result = kb("read")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "Usage: kb read LOCATOR...\n"


def test_retired_sources_option_is_a_usage_error(kb: Kb) -> None:
    result = kb("read", "knowledge/infra/plex.md", "--sources")
    assert result.returncode == 1
    assert result.stderr == "Unknown option: --sources\n"


def test_missing_file_is_reported(kb: Kb) -> None:
    result = kb("read", "knowledge/infra/nope.md")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith(
        'kb read: no file, title, or alias matches "knowledge/infra/nope.md"\n'
    )


def test_ambiguous_file_name_lists_the_candidates(kb: Kb) -> None:
    result = kb("read", "backups.md")
    assert result.returncode == 1
    assert result.stderr == (
        'kb read: "backups.md" matches 2 files:\n'
        "  knowledge/infra/backups.md\n"
        "  knowledge/rules/backups.md\n"
    )


def test_missing_section_lists_the_file_locators(kb: Kb) -> None:
    result = kb("read", "knowledge/infra/nas.md#9")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == (
        "kb read: knowledge/infra/nas.md has no section 9. Its locators:\n"
        "  knowledge/infra/nas.md#title | NAS\n"
        "  knowledge/infra/nas.md#1 | Restart order\n"
        "  knowledge/infra/nas.md#2 | Power loss\n"
    )


def test_locators_before_a_failure_are_printed_and_later_ones_are_not(kb: Kb) -> None:
    result = kb(
        "read",
        "knowledge/infra/nas.md#2",
        "knowledge/infra/nas.md#9",
        "knowledge/infra/plex.md#2",
    )
    assert result.returncode == 1
    assert result.stdout == POWER_LOSS
    assert "has no section 9" in result.stderr


def test_symlink_outside_the_content_root_is_refused(kb: Kb) -> None:
    outside = kb.content.parent / "outside.md"
    outside.write_text("# Outside\n\nNot part of the repository.\n", encoding="utf-8")
    (kb.content / "knowledge" / "leak.md").symlink_to(outside)
    result = kb("read", "knowledge/leak.md")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "kb read: knowledge/leak.md resolves outside the content repository\n"


def test_relative_path_outside_the_content_root_is_refused(kb: Kb) -> None:
    (kb.content.parent / "outside.md").write_text("# Outside\n", encoding="utf-8")
    result = kb("read", "../outside.md")
    assert result.returncode == 1
    assert result.stderr == "kb read: ../outside.md resolves outside the content repository\n"
