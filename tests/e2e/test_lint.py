"""End-to-end tests for `kb lint`."""

import shutil
from pathlib import Path

import pytest

from .harness import Kb, link_fixture_pages, run_git


def test_help_describes_paths_and_switches(kb: Kb) -> None:
    result = kb("lint", "--help")

    assert result.returncode == 0
    assert result.stdout == (
        "Usage: kb lint [PATH...] [--strict] [--verbose]\n"
        "       kb lint --stale [N]\n"
        "       kb lint --records-since SHA --git-dir BARE [--until SHA]\n\n"
        "Check article structure and metadata. PATH is under knowledge/ "
        "(default: all of knowledge/). --strict treats deprecation warnings as errors "
        "and applies V8 to every page.\n"
        "Without PATH or --strict, warnings are summarized unless you pass --verbose.\n"
        "--stale lists the oldest dates in Status and Open items (default: 20).\n"
        "--records-since checks V5 source-record immutability after SHA through BARE's HEAD, "
        "or --until SHA. SHA must be an ancestor of the range end.\n"
    )
    assert result.stderr == ""


def test_strict_lint_runs_on_an_archive_without_git(kb: Kb, tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    for name in ("knowledge", "sources", "questions"):
        source = kb.content / name
        if source.exists():
            shutil.copytree(source, archive / name)

    result = kb("lint", "--strict", env={"KB_CONTENT": str(archive)})

    assert result.returncode in {0, 1}
    assert "Lint:" in result.stdout
    assert result.stderr == ""


def test_records_since_checks_a_bare_repository_range(git_kb: Kb, tmp_path: Path) -> None:
    source = git_kb.content / "sources" / "vendor-guide.md"
    baseline = git_kb.git("rev-parse", "HEAD").strip()
    bare = tmp_path / "content.git"
    git_kb.git("clone", "--bare", str(git_kb.content), str(bare))

    source.write_text(source.read_text(encoding="utf-8") + "Changed body.\n", encoding="utf-8")
    git_kb.git("add", "sources/vendor-guide.md")
    git_kb.git("commit", "-q", "-m", "Change an existing source record")
    git_kb.git("push", "-q", str(bare), "main")
    end_commit = git_kb.git("rev-parse", "HEAD").strip()

    result = git_kb(
        "lint", "--records-since", baseline, "--until", end_commit, "--git-dir", str(bare)
    )

    assert result.returncode == 1
    assert (
        "sources/vendor-guide.md:1: error: V5: existing source records allow only adding superseded_by"
        in (result.stdout)
    )
    assert result.stdout.endswith(f"V5: 1 error(s) after {baseline} through {end_commit}\n")


def test_records_since_rejects_a_non_ancestor_with_exit_two(git_kb: Kb, tmp_path: Path) -> None:
    baseline = git_kb.git("rev-parse", "HEAD").strip()
    bare = tmp_path / "content.git"
    git_kb.git("clone", "--bare", str(git_kb.content), str(bare))
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    run_git(unrelated, "init", "-q", "-b", "main")
    run_git(unrelated, "config", "user.name", "Test Author")
    run_git(unrelated, "config", "user.email", "author@example.invalid")
    (unrelated / "README.md").write_text("Unrelated history.\n", encoding="utf-8")
    run_git(unrelated, "add", "README.md")
    run_git(unrelated, "commit", "-q", "-m", "Create unrelated history")
    run_git(unrelated, "push", "-q", "--force", str(bare), "main")

    result = git_kb("lint", "--records-since", baseline, "--git-dir", str(bare))

    assert result.returncode == 2
    assert "is not an ancestor of range end" in result.stderr


def test_clean_article_has_the_exact_summary(kb: Kb) -> None:
    article = kb.content / "knowledge" / "clean.md"
    article.write_text(
        "---\ntitle: Clean\nupdated: 2026-10-20\n---\n# Clean\n",
        encoding="utf-8",
    )

    link_fixture_pages(kb)
    result = kb("lint", "knowledge/clean.md")

    assert result.returncode == 0
    assert result.stdout == "Lint: 0 errors, 0 warnings in 1 file(s)\n"
    assert result.stderr == ""


def test_v8_requires_dates_and_citations_only_after_page_migration(kb: Kb) -> None:
    migrated = "knowledge/migrated.md"
    legacy = "knowledge/legacy.md"
    body = (
        "# Migrated\n\n## Status\n\n"
        "Current as of 2026-11-01.[^good] Another current as of 2026-11-02.\n\n"
        "## Decisions\n\n- 2026-11-03: Decision without a citation.\n\n"
        "## History\n\n- Previous value without a date.[^good]\n\n"
        "[^good]: Alex, 2026-11-01\n"
    )
    (kb.content / migrated).write_text(
        "---\ntitle: Migrated\nupdated: 2026-11-30\n---\n" + body,
        encoding="utf-8",
    )
    (kb.content / legacy).write_text(
        "---\ntitle: Legacy\nupdated: 2026-11-30\nttl: 30\n---\n"
        + body.replace("# Migrated", "# Legacy"),
        encoding="utf-8",
    )
    link_fixture_pages(kb)

    migrated_result = kb("lint", migrated)
    legacy_result = kb("lint", legacy)

    assert migrated_result.returncode == 1
    assert f"{migrated}:13: error: V8: Decisions list entry must cite a footnote" in (
        migrated_result.stdout
    )
    assert f"{migrated}:17: error: V8: History list entry must start with a YYYY-MM-DD date" in (
        migrated_result.stdout
    )
    assert f"{migrated}:9: error: V8: sentence with an as-of date must cite a footnote" in (
        migrated_result.stdout
    )
    assert legacy_result.returncode == 0
    assert legacy_result.stdout == (
        f"{legacy}:4: warning: deprecated: front matter ttl\n"
        "Lint: 0 errors, 1 warning in 1 file(s)\n"
    )

    strict = kb("lint", legacy, "--strict")
    assert strict.returncode == 1
    assert f"{legacy}:18: error: V8: History list entry must start with a YYYY-MM-DD date" in (
        strict.stdout
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("title: Shared Name", 'title: "  shared   name  "'),
        ("title: First\naliases:\n  - 3Gen", "title: Second\naliases:\n  - 3gen"),
        ("title: First\naliases:\n  - Shared Name", "title: shared name"),
    ],
)
def test_v4_finds_duplicate_titles_and_aliases_outside_the_selected_path(
    kb: Kb, first: str, second: str
) -> None:
    first_path = "knowledge/first.md"
    second_path = "knowledge/second.md"
    for path, front in ((first_path, first), (second_path, second)):
        (kb.content / path).write_text(
            f"---\n{front}\nupdated: 2026-11-30\n---\n# Heading\n", encoding="utf-8"
        )

    link_fixture_pages(kb)
    for path, other in ((first_path, second_path), (second_path, first_path)):
        result = kb("lint", path)

        assert result.returncode == 1
        lines = result.stdout.splitlines()
        finding = next(line for line in lines if ": error: V4:" in line)
        assert finding.startswith(f"{path}:")
        assert finding.endswith(f"also used by {other}")
        assert any(": warning: front-matter title differs from H1" in line for line in lines)
        assert lines[-1] == "Lint: 1 error, 1 warning in 1 file(s)"


def test_v4_allows_repeated_names_within_one_page(kb: Kb) -> None:
    path = "knowledge/siding.md"
    (kb.content / path).write_text(
        "---\ntitle: Siding\naliases:\n  - SIDING\n  - 3Gen\n  - 3gen\n"
        "updated: 2026-11-30\n---\n# Siding\n",
        encoding="utf-8",
    )

    link_fixture_pages(kb)
    assert kb("lint", path).stdout == "Lint: 0 errors, 0 warnings in 1 file(s)\n"


def test_rule_fixtures_report_only_their_expected_findings(kb: Kb) -> None:
    link_fixture_pages(kb)
    result = kb("lint", "knowledge/rules")

    assert result.returncode == 1
    assert result.stdout == (
        "knowledge/rules/backups.md:6: warning: front-matter title differs from H1\n"
        "knowledge/rules/crlf-line-endings.md:6: warning: front-matter title differs from H1\n"
        "knowledge/rules/frontmatter-block-lists.md:8: warning: deprecated: front matter sources\n"
        "knowledge/rules/frontmatter-block-lists.md:14: warning: front-matter title differs from H1\n"
        "knowledge/rules/frontmatter-quoted.md:7: warning: front-matter title differs from H1\n"
        "knowledge/rules/heading-errors.md:6: warning: front-matter title differs from H1\n"
        "knowledge/rules/heading-errors.md:7: error: second H1 (one article, one H1)\n"
        "knowledge/rules/heading-errors.md:8: error: unclosed code fence\n"
        "knowledge/rules/heading-warnings.md:7: warning: H2 is 51 lines (max 50): Repeated heading\n"
        "knowledge/rules/heading-warnings.md:58: warning: duplicate H2 text: Repeated heading\n"
        "knowledge/rules/invalid-date.md:3: error: updated is not a YYYY-MM-DD date\n"
        "knowledge/rules/metadata-unclosed.md:9: error: section metadata comment is unclosed\n"
        "knowledge/rules/metadata-values.md:9: warning: deprecated: section marker\n"
        "knowledge/rules/metadata-values.md:12: warning: deprecated: section marker\n"
        "knowledge/rules/metadata-values.md:15: warning: deprecated: section marker\n"
        "knowledge/rules/metadata-values.md:18: warning: deprecated: section marker\n"
        "knowledge/rules/metadata-values.md:21: warning: deprecated: section marker\n"
        "knowledge/rules/metadata-values.md:24: warning: deprecated: section marker\n"
        "knowledge/rules/metadata-values.md:27: warning: deprecated: section marker\n"
        "knowledge/rules/metadata-values.md:30: warning: deprecated: section marker\n"
        "knowledge/rules/no-date.md:1: error: front matter missing updated\n"
        "knowledge/rules/no-front-matter.md:1: error: front matter missing title\n"
        "knowledge/rules/no-front-matter.md:1: error: front matter missing updated\n"
        "knowledge/rules/no-h1.md:1: error: no H1\n"
        "knowledge/rules/section-metadata.md:4: warning: deprecated: front matter conflict\n"
        "knowledge/rules/section-metadata.md:9: warning: deprecated: section marker\n"
        "knowledge/rules/section-metadata.md:15: warning: deprecated: section marker\n"
        "knowledge/rules/section-metadata.md:21: warning: deprecated: section marker\n"
        "knowledge/rules/section-metadata.md:27: warning: deprecated: section marker\n"
        "knowledge/rules/section-metadata.md:33: warning: deprecated: section marker\n"
        "knowledge/rules/section-metadata.md:42: warning: deprecated: section marker\n"
        "knowledge/rules/section-metadata.md:48: error: section metadata has trailing text\n"
        "knowledge/rules/section-metadata.md:58: warning: deprecated: section marker\n"
        "knowledge/rules/unclosed-front-matter.md:1: error: front matter missing title\n"
        "knowledge/rules/unclosed-front-matter.md:1: error: front matter missing updated\n"
        "Lint: 11 errors, 24 warnings in 15 file(s)\n"
    )
    assert result.stderr == ""


def test_no_path_checks_all_markdown_files_under_knowledge(kb: Kb) -> None:
    expected_files = len(list((kb.content / "knowledge").rglob("*.md")))

    result = kb("lint")

    assert result.returncode == 1
    assert f"in {expected_files} file(s)\n" in result.stdout
    assert "sources/vendor-guide.md" not in result.stdout


def test_warning_only_output_exits_successfully(kb: Kb) -> None:
    link_fixture_pages(kb)
    result = kb("lint", "knowledge/rules/heading-warnings.md")

    assert result.returncode == 0
    assert result.stdout == (
        "knowledge/rules/heading-warnings.md:7: warning: "
        "H2 is 51 lines (max 50): Repeated heading\n"
        "knowledge/rules/heading-warnings.md:58: warning: "
        "duplicate H2 text: Repeated heading\n"
        "Lint: 0 errors, 2 warnings in 1 file(s)\n"
    )
    assert result.stderr == ""


def test_reports_structural_findings_in_path_and_line_order(kb: Kb) -> None:
    long_section = "## Repeated\n" + "body\n" * 50
    content = (
        "---\n"
        "title: Example\n"
        "updated: invalid\n"
        "---\n"
        "# Title\n"
        "# Second title\n" + long_section + "## Repeated\n"
    )
    (kb.content / "knowledge" / "sample.md").write_text(content, encoding="utf-8")

    link_fixture_pages(kb)
    result = kb("lint", "knowledge/sample.md")

    assert result.returncode == 1
    assert result.stdout == (
        "knowledge/sample.md:3: error: updated is not a YYYY-MM-DD date\n"
        "knowledge/sample.md:5: warning: front-matter title differs from H1\n"
        "knowledge/sample.md:6: error: second H1 (one article, one H1)\n"
        "knowledge/sample.md:7: warning: H2 is 51 lines (max 50): Repeated\n"
        "knowledge/sample.md:58: warning: duplicate H2 text: Repeated\n"
        "Lint: 2 errors, 3 warnings in 1 file(s)\n"
    )
    assert result.stderr == ""


def test_path_outside_knowledge_is_a_usage_error(kb: Kb) -> None:
    result = kb("lint", "sources/vendor-guide.md")

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Usage: kb lint [PATH...] [--strict] [--verbose]\n"
        "       kb lint --stale [N]\n"
        "       kb lint --records-since SHA --git-dir BARE [--until SHA]\n"
    )


def test_each_legacy_marker_warns_once_and_strict_lint_promotes_it(kb: Kb) -> None:
    article = "knowledge/legacy.md"
    (kb.content / article).write_text(
        "---\ntitle: Legacy\nupdated: 2026-10-20\n---\n# Legacy\n\n"
        "## Section\n<!-- kb-section: verified=bad;\n"
        "    ttl=0; verified=2026-01-01; effective=2026-09-01 -->\n\n"
        "### Child\n\nStatement.\n",
        encoding="utf-8",
    )

    finding = f"{article}:8: warning: deprecated: section marker\n"

    link_fixture_pages(kb)
    normal = kb("lint", article)
    strict = kb("lint", "--strict", article)

    assert normal.returncode == 0
    assert normal.stdout == finding + "Lint: 0 errors, 1 warning in 1 file(s)\n"
    assert strict.returncode == 1
    assert strict.stdout == (
        finding.replace(": warning: ", ": error: ") + "Lint: 1 error, 0 warnings in 1 file(s)\n"
    )


def test_strict_promotes_each_legacy_front_matter_warning_to_an_error(kb: Kb) -> None:
    article = "knowledge/legacy.md"
    (kb.content / article).write_text(
        "---\ntitle: Legacy\nupdated: 2026-10-20\nttl: 0\nverified: bad\n"
        "sources:\n  - missing.md\n---\n# Legacy\n",
        encoding="utf-8",
    )
    findings = "".join(
        f"{article}:{line}: warning: deprecated: front matter {field}\n"
        for line, field in enumerate(("ttl", "verified", "sources"), 4)
    )

    link_fixture_pages(kb)
    normal = kb("lint", article)
    strict = kb("lint", "--strict", article)

    assert normal.returncode == 0, normal.stderr
    assert normal.stdout == findings + "Lint: 0 errors, 3 warnings in 1 file(s)\n"
    assert strict.returncode == 1
    assert strict.stdout == (
        findings.replace(": warning: ", ": error: ") + "Lint: 3 errors, 0 warnings in 1 file(s)\n"
    )


def test_stale_lists_oldest_dates_with_their_most_specific_matching_locator(kb: Kb) -> None:
    article = "knowledge/current.md"
    (kb.content / article).write_text(
        "---\ntitle: Current\nupdated: 2026-11-30\n---\n# Current\n"
        "## Status\nOther fact as of 2026-09-01.\nPrimary fact AS OF 2026-01-01.\n"
        "### OPEN ITEMS\nFollow-up as of 2026-06-01.\n"
        "## History\nPrevious fact as of 2020-01-01.\n",
        encoding="utf-8",
    )
    expected = [
        f"{article}#1 | Status | as of 2026-01-01",
        f"{article}#1.1 | OPEN ITEMS | as of 2026-06-01",
        f"{article}#1 | Status | as of 2026-09-01",
    ]

    for arguments, lines in (((), expected), (("2",), expected[:2])):
        result = kb("lint", "--stale", *arguments)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == lines


def test_stale_default_limits_output_to_twenty_dates(kb: Kb) -> None:
    article = kb.content / "knowledge" / "current.md"
    article.write_text(
        "---\ntitle: Current\nupdated: 2026-11-30\n---\n# Current\n## Open items\n"
        + "".join(f"Fact as of 2026-01-{day:02d}.\n" for day in range(21, 0, -1)),
        encoding="utf-8",
    )

    result = kb("lint", "--stale")

    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 20
    assert result.stdout.splitlines()[-1].endswith("as of 2026-01-20")


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (("0",), "Option --stale must be a positive integer"),
        (("--strict",), "Usage: kb lint"),
        (("--verbose",), "Usage: kb lint"),
        (("2", "knowledge/infra"), "Usage: kb lint"),
    ],
)
def test_stale_rejects_invalid_arguments(kb: Kb, options: tuple[str, ...], message: str) -> None:
    result = kb("lint", "--stale", *options)

    assert result.returncode == 1
    assert result.stderr.startswith(message)


def test_runtime_path_error_uses_the_lint_prefix(kb: Kb) -> None:
    result = kb("lint", "knowledge/missing.md")

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "lint: no such path: knowledge/missing.md\n"


def test_missing_and_escaping_references_report_their_source_lines(kb: Kb) -> None:
    article = kb.content / "knowledge" / "references.md"
    article.write_text(
        "---\n"
        "title: Reference failures\n"
        "updated: 2026-10-20\n"
        "sources:\n"
        "  - missing-source.md#nope\n"
        "  - ../../outside-source.md\n"
        "  - knowledge/infra/nas.md#missing-source-fragment\n"
        "---\n"
        "\n"
        "# Reference failures\n"
        "[missing](missing-link.md)\n"
        "[escape](../../outside.md)\n"
        "[missing heading](infra/nas.md#missing)\n"
        "[fenced heading](rules/sections-structure.md#not-a-heading-inside-a-fence)\n"
        "\n"
        "## Section sources\n"
        "<!-- kb-section: sources=missing-section-source.md#nope -->\n",
        encoding="utf-8",
    )

    link_fixture_pages(kb)
    result = kb("lint", "knowledge/references.md")

    assert result.returncode == 1
    assert result.stdout == (
        "knowledge/references.md:4: warning: deprecated: front matter sources\n"
        "knowledge/references.md:11: error: missing local Markdown link target: missing-link.md\n"
        "knowledge/references.md:12: error: local Markdown link escapes content root: ../../outside.md\n"
        "knowledge/references.md:13: error: missing local Markdown link anchor '#missing': infra/nas.md#missing\n"
        "knowledge/references.md:14: error: missing local Markdown link anchor "
        "'#not-a-heading-inside-a-fence': "
        "rules/sections-structure.md#not-a-heading-inside-a-fence\n"
        "knowledge/references.md:17: warning: deprecated: section marker\n"
        "Lint: 4 errors, 2 warnings in 1 file(s)\n"
    )
    assert result.stderr == ""


def test_existing_link_fragments_resolve(kb: Kb) -> None:
    target = kb.content / "knowledge" / "target.md"
    target.write_text(
        "---\n"
        "title: Reference target\n"
        "updated: 2026-10-20\n"
        "---\n"
        "# Target\n"
        "Top text.\n"
        "## Exact Heading\n"
        "Section text.\n"
        "## GitHub Heading\n"
        "Heading text.\n"
        "### Child Heading\n"
        "Child text.\n",
        encoding="utf-8",
    )
    source = kb.content / "knowledge" / "reference-source.md"
    source.write_text(
        "---\n"
        "title: Reference source\n"
        "updated: 2026-10-20\n"
        "sources:\n"
        "  - knowledge/target.md#1\n"
        "  - knowledge/target.md#title\n"
        "  - knowledge/target.md#top\n"
        "  - knowledge/target.md#Exact Heading\n"
        "  - knowledge/target.md#github-heading\n"
        "  - knowledge/target.md#Child Heading\n"
        "  - sources/vendor-guide.md#Firmware update\n"
        "  - observations/archived/20260412T101500-a1b2c3d4.md\n"
        "---\n"
        "# Reference source\n"
        "[child](target.md#child-heading)\n"
        "[exact](<../sources/vendor-guide.md#Firmware update>)\n"
        "`[inline code](missing-inline.md)`\n"
        "```markdown\n"
        "[fenced code](missing-fenced.md)\n"
        "```\n"
        "\n"
        "## Section sources\n"
        "<!-- kb-section: sources=knowledge/target.md#Child Heading -->\n",
        encoding="utf-8",
    )

    link_fixture_pages(kb)
    result = kb("lint", "knowledge/reference-source.md")

    assert result.returncode == 0
    assert result.stdout == (
        "knowledge/reference-source.md:4: warning: deprecated: front matter sources\n"
        "knowledge/reference-source.md:23: warning: deprecated: section marker\n"
        "Lint: 0 errors, 2 warnings in 1 file(s)\n"
    )
    assert result.stderr == ""


def test_external_mailto_and_absolute_references_are_skipped(kb: Kb) -> None:
    article = kb.content / "knowledge" / "external-references.md"
    article.write_text(
        "---\n"
        "title: External references\n"
        "updated: 2026-10-20\n"
        "---\n"
        "# External references\n"
        "[url](https://example.invalid/guide)\n"
        "[mail](mailto:help@example.invalid)\n"
        "[absolute](/absolute/guide.md)\n"
        "[protocol relative](//example.invalid/guide)\n",
        encoding="utf-8",
    )

    link_fixture_pages(kb)
    result = kb("lint", "knowledge/external-references.md")

    assert result.returncode == 0
    assert result.stdout == "Lint: 0 errors, 0 warnings in 1 file(s)\n"
    assert result.stderr == ""
