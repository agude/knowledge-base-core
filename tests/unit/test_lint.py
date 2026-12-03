"""Unit tests for article structure and metadata checks."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kb import corpus, lint, model, question, snapshot
from kb.commands import lint as lint_command
from kb.errors import KbError


@pytest.mark.parametrize("option", ["--records-since", "--until", "--git-dir"])
def test_lint_rejects_removed_record_range_options(option: str) -> None:
    with pytest.raises(KbError, match=rf"^Unknown option: {option}$"):
        lint_command.run([option, "value"])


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


def v8_findings(body: str) -> list[tuple[int, str]]:
    """Return V8 findings from an otherwise valid migrated article."""
    document = model.parse("knowledge/test.md", valid_article(f"# Example\n\n{body}"))
    return [
        (finding.line, finding.message)
        for finding in lint.check_document(document)
        if finding.message.startswith("V8:")
    ]


def _write(root: Path, path: str, text: str, *, crlf: bool = False) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    data = text.replace("\n", "\r\n") if crlf else text
    target.write_bytes(data.encode("utf-8"))


def _conflict_text(target: str, sources: tuple[str, str]) -> str:
    return question.render(
        "Disputed owner",
        "knowledge/home",
        "The owner is not settled.",
        "/work",
        "host",
        datetime(2026, 10, 26, 12, tzinfo=UTC),
        target=target,
        claims=(question.Claim("Owner A", sources[0]), question.Claim("Owner B", sources[1])),
    )


@pytest.mark.parametrize("path", ["sources/receipt.md", "questions/resolved/q.md"])
def test_historical_records_can_contain_dangling_links(tmp_path: Path, path: str) -> None:
    knowledge = "../" * len(Path(path).parent.parts) + "knowledge"
    document = model.parse(path, f"[Old page]({knowledge}/moved.md#1)\n")

    assert lint.reference_findings(tmp_path, document, {}) == []


@pytest.mark.parametrize(
    ("article", "slug", "valid", "crlf"),
    [
        pytest.param("# Home\n\n## Status\n\nCurrent.\n", "status", True, False, id="h2"),
        pytest.param("# Home\n\n### Status\n\nCurrent.\n", "status", True, False, id="h3"),
        pytest.param(
            "# Home\n\n## Status e.g. NAS\n\nCurrent.\n",
            "status-eg-nas",
            True,
            False,
            id="abbreviation",
        ),
        pytest.param(
            "# Home\n\n```md\n## Status\n```\n",
            "status",
            False,
            False,
            id="fenced-code",
        ),
        pytest.param("# Home\n\n- ## Status\n", "status", False, False, id="list"),
        pytest.param(
            "# Home\n\n- Parent\n  - ## Status\n", "status", False, False, id="nested-list"
        ),
        pytest.param(
            "# Home\n\n| ## Status |\n|---|\n| Current |\n",
            "status",
            False,
            False,
            id="table",
        ),
        pytest.param(
            "# Home\n\n## Status\n\nCurrent.\n",
            "status",
            True,
            True,
            id="crlf",
        ),
    ],
)
def test_conflict_targets_must_resolve_to_a_markdown_heading(
    tmp_path: Path, article: str, slug: str, valid: bool, crlf: bool
) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home/x.md", article, crlf=crlf)
    _write(root, "sources/evidence.md", "# Evidence\n\n## Detail\n\nPrimary source.\n")
    _write(root, "observations/archived/owner.md", "# Archived observation\n\nOwner B.\n")
    _write(
        root,
        "questions/open/conflict.md",
        _conflict_text(
            f"knowledge/home/x.md#{slug}",
            ("sources/evidence.md#1", "observations/archived/owner.md"),
        ),
    )

    findings = lint.question_findings(root)

    if valid:
        assert findings == []
    else:
        assert any("no heading slug" in finding.message for finding in findings)


@pytest.mark.parametrize(
    ("context", "expected"),
    [
        pytest.param("knowledge/home", None, id="directory"),
        pytest.param("knowledge/home/x.md", None, id="article"),
        pytest.param("sources/evidence.md", None, id="source-record"),
        pytest.param("knowledge", None, id="empty-area-root"),
        pytest.param("knowledge/missing", "context does not resolve", id="missing"),
        pytest.param("../outside", "context does not resolve", id="traversal"),
    ],
)
def test_open_question_context_paths_must_resolve(
    tmp_path: Path, context: str, expected: str | None
) -> None:
    root = tmp_path / "content"
    if context in {"knowledge/home", "knowledge/home/x.md"}:
        _write(root, "knowledge/home/x.md", "# Home\n\n## Status\n")
    if context == "sources/evidence.md":
        _write(root, "sources/evidence.md", "# Evidence\n")
    _write(
        root, "questions/open/gap.md", f"---\ntitle: Question\ncontext: {context}\n---\n\nWhy?\n"
    )

    findings = lint.question_findings(root)

    if expected is None:
        assert findings == []
    else:
        assert any(expected in finding.message for finding in findings)


def test_question_validation_lists_only_each_context_subtree_for_many_questions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home.md", "# Home\n")
    for number in range(25):
        _write(
            root,
            f"questions/open/question-{number}.md",
            "---\ntitle: Question\ncontext: knowledge/home/missing.md\n---\n\nWhy?\n",
        )
    original = corpus.markdown_files
    all_markdown_calls = 0
    context_subtrees: list[str] = []

    def count_all_markdown(repository: Path, under: str) -> list[str]:
        nonlocal all_markdown_calls
        if under == ".":
            all_markdown_calls += 1
        elif under.startswith("knowledge/"):
            context_subtrees.append(under)
        return original(repository, under)

    monkeypatch.setattr(corpus, "markdown_files", count_all_markdown)

    findings = lint.question_findings(root, content=snapshot.Worktree(root))
    assert len(findings) == 25
    assert all("question context does not resolve" in item.message for item in findings)
    assert all_markdown_calls == 0
    assert context_subtrees == [
        "knowledge/home/missing.md",
        "knowledge/knowledge/home/missing.md",
        "knowledge/home",
    ]


def test_conflict_claim_symlink_must_resolve_within_sources(tmp_path: Path) -> None:
    root = tmp_path / "content"
    question_path = "questions/open/conflict.md"
    files = {
        "knowledge/home.md": (
            "100644",
            b"# Home\n\n## Detail\n\nCurrent.\n",
        ),
        "knowledge/evidence.md": (
            "100644",
            b"# Evidence\n\n## Detail\n\nOutside the source area.\n",
        ),
        "sources": ("120000", b"knowledge"),
        question_path: (
            "100644",
            _conflict_text(
                "knowledge/home.md#detail",
                ("sources/evidence.md#detail", "Alex, 2026-10-20"),
            ).encode(),
        ),
    }
    content = snapshot.GitFiles(root, files)

    findings = lint.question_findings(root, content=content, paths=(question_path,))

    assert any(
        "conflict claim source resolves outside sources/" in item.message for item in findings
    )


@pytest.mark.parametrize(
    "field",
    [pytest.param("kind: note", id="unknown"), pytest.param("kind:\n  - gap", id="list")],
)
def test_open_question_kind_must_be_gap_or_conflict(tmp_path: Path, field: str) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home/x.md", "# Home\n\n## Status\n")
    _write(
        root,
        "questions/open/gap.md",
        f"---\ntitle: Question\ncontext: knowledge/home\n{field}\n---\n\nWhy?\n",
    )

    findings = lint.question_findings(root)

    assert any("V6: unknown question kind" in finding.message for finding in findings)


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        pytest.param(None, "proposal question is missing target", id="missing-target"),
        pytest.param("relative/AGENTS.md", "invalid proposal target", id="bare-relative"),
        pytest.param("/outside/AGENTS.md", None, id="external-target"),
    ],
)
def test_proposal_lint_validates_target_without_checking_context(
    tmp_path: Path, target: str | None, expected: str | None
) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home.md", "# Home\n")
    fields = "---\ntitle: Proposal\ncontext: /not/a/content/context\nkind: proposal\n"
    if target is not None:
        fields += f'target: "{target}"\n'
    _write(root, "questions/open/proposal.md", fields + "---\n\nChange this file.\n")

    findings = lint.question_findings(root)
    messages = [finding.message for finding in findings]

    assert not any("context does not resolve" in message for message in messages)
    if expected is None:
        assert findings == []
    else:
        assert any(expected in message for message in messages)
        assert not any(message.startswith("V6:") for message in messages)


def test_proposal_lint_refuses_targets_in_content_areas(tmp_path: Path) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home.md", "# Home\n")
    target = root / "knowledge" / "home.md"
    _write(
        root,
        "questions/open/proposal.md",
        '---\ntitle: Proposal\nkind: proposal\ntarget: "'
        + str(target)
        + '"\n---\n\nChange this file.\n',
    )

    findings = lint.question_findings(root)

    assert [finding.message for finding in findings] == [
        "invalid proposal target: target resolves under the content repository's content areas"
    ]


@pytest.mark.parametrize(
    "target",
    [
        pytest.param("knowledge/missing.md#status", id="missing-article"),
        pytest.param("sources/evidence.md#evidence", id="wrong-area"),
        pytest.param("knowledge/home/x.md#", id="empty-fragment"),
    ],
)
def test_conflict_target_paths_and_fragments_must_resolve(tmp_path: Path, target: str) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home/x.md", "# Home\n\n## Status\n")
    _write(root, "sources/evidence.md", "# Evidence\n")
    _write(root, "sources/claim-a.md", "# Evidence\n")
    _write(root, "observations/archived/owner.md", "# Archived owner\n")
    _write(
        root,
        "questions/open/conflict.md",
        _conflict_text(target, ("sources/claim-a.md", "observations/archived/owner.md")),
    )

    findings = lint.question_findings(root)

    assert any("V6: conflict target" in finding.message for finding in findings)


def test_conflict_question_requires_at_least_two_claims(tmp_path: Path) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home/x.md", "# Home\n\n## Status\n")
    _write(root, "sources/claim-a.md", "# Evidence\n")
    _write(
        root,
        "questions/open/conflict.md",
        question.render(
            "Disputed owner",
            "knowledge/home",
            "The owner is not settled.",
            "/work",
            "host",
            datetime(2026, 10, 26, 12, tzinfo=UTC),
            target="knowledge/home/x.md#status",
            claims=(question.Claim("Owner A", "sources/claim-a.md"),),
        ),
    )

    findings = lint.question_findings(root)

    assert any("V6: conflict question needs at least two claims" in f.message for f in findings)


@pytest.mark.parametrize(
    ("source", "valid"),
    [
        pytest.param("sources/evidence.md#1", True, id="source-section"),
        pytest.param("observations/archived/owner.md", True, id="archived-observation"),
        pytest.param("observations/archived/pending-owner.md#1", True, id="archived-pending-copy"),
        pytest.param("Alex, 2026-11-01", True, id="personal-date"),
        pytest.param("sources/missing.md", False, id="missing-record"),
        pytest.param("observations/pending/owner.md", False, id="pending-observation"),
        pytest.param("sources/evidence.md#missing", False, id="missing-source-fragment"),
    ],
)
def test_conflict_claim_sources_must_resolve(tmp_path: Path, source: str, valid: bool) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home/x.md", "# Home\n\n## Status\n")
    _write(root, "sources/evidence.md", "# Evidence\n\n## Detail\n\nPrimary source.\n")
    _write(root, "observations/archived/owner.md", "# Archived observation\n\nOwner B.\n")
    if source.startswith("observations/archived/pending-owner.md"):
        _write(
            root,
            "observations/pending/pending-owner.md",
            "# Pending observation\n\n## Detail\n\nOwner C.\n",
        )
    _write(
        root,
        "questions/open/conflict.md",
        _conflict_text("knowledge/home/x.md#status", (source, "observations/archived/owner.md")),
    )

    findings = lint.question_findings(root)

    if valid:
        assert findings == []
    else:
        assert any("claim source" in finding.message for finding in findings)


def test_invalid_claim_yaml_names_the_required_json_form_without_a_claim_count_error(
    tmp_path: Path,
) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home/x.md", "# Home\n\n## Status\n")
    _write(root, "sources/evidence.md", "# Evidence\n")
    _write(
        root,
        "questions/open/conflict.md",
        "---\ntitle: Conflict\ncontext: knowledge/home\nkind: conflict\n"
        "target: knowledge/home/x.md#status\nclaims:\n"
        "  - text: One\n    source: sources/evidence.md\n"
        "  - text: Two\n    source: sources/evidence.md\n---\n\nWhy?\n",
    )

    messages = [finding.message for finding in lint.question_findings(root)]

    assert any("one JSON object per line" in message for message in messages)
    assert not any("needs at least two claims" in message for message in messages)


def test_identical_claims_are_rejected_by_v6(tmp_path: Path) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home/x.md", "# Home\n\n## Status\n")
    _write(root, "sources/evidence.md", "# Evidence\n")
    claim = question.Claim("First", "sources/evidence.md")
    _write(
        root,
        "questions/open/conflict.md",
        question.render(
            "Conflict",
            "knowledge/home",
            "Why?",
            "/work",
            "host",
            datetime(2026, 10, 26, 12, tzinfo=UTC),
            target="knowledge/home/x.md#status",
            claims=(claim, claim),
        ),
    )

    findings = lint.question_findings(root)

    assert any("identical duplicate claims" in finding.message for finding in findings)


def test_missing_context_suggests_the_nearest_existing_area(tmp_path: Path) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home/x.md", "# Home\n")
    _write(
        root,
        "questions/open/missing.md",
        "---\ntitle: Missing\ncontext: knowledge/home/not-yet.md\n---\n\nWhy?\n",
    )

    findings = lint.question_findings(root)

    assert any("use knowledge/home" in finding.message for finding in findings)


def test_missing_conflict_target_names_the_missing_page(tmp_path: Path) -> None:
    root = tmp_path / "content"
    _write(root, "knowledge/home/x.md", "# Home\n")
    _write(root, "sources/evidence.md", "# Evidence\n")
    _write(
        root,
        "questions/open/conflict.md",
        _conflict_text(
            "knowledge/home/missing.md#status",
            ("sources/evidence.md", "Alex, 2026-11-01"),
        ),
    )

    findings = lint.question_findings(root)

    assert any("missing target page" in finding.message for finding in findings)


def test_archived_footnote_locator_resolves_through_a_pending_copy(tmp_path: Path) -> None:
    root = tmp_path / "content"
    _write(root, "observations/pending/current.md", "# Pending\n\n## Detail\n")
    source = model.parse(
        "knowledge/source.md",
        "# Source\n\nA fact.[^proof]\n\n[^proof]: `observations/archived/current.md#detail`\n",
    )

    findings = lint.reference_findings(root, source, {})

    assert findings == []


@pytest.mark.parametrize(
    "items",
    [
        "- 2026-11-01: Parent.[^proof]\n  - nested child without a date or citation",
        "- 2026-11-01: Parent\n  - nested child cites the parent.[^proof]",
        "- 2026-11-01: Parent\n\n  Continuation paragraph cites the parent.[^proof]",
        "- 2026-11-01: Parent.[^proof]\n\n  - nested child after a blank line",
        "- 2026-11-01: Parent.[^proof]\n  1. nested ordered child",
    ],
)
def test_v8_checks_only_top_level_history_items_and_cites_the_whole_item(items: str) -> None:
    assert v8_findings(f"## History\n\n{items}\n\n[^proof]: Alex, 2026-11-01\n") == []


@pytest.mark.parametrize("heading", ["Decisions", "History"])
def test_v8_checks_list_items_in_h3_subsections(heading: str) -> None:
    assert v8_findings(f"## {heading}\n\n### Earlier\n\n- Old entry without a date.[^proof]\n") == [
        (11, f"V8: {heading} list entry must start with a YYYY-MM-DD date"),
    ]


def test_v8_ignores_a_list_inside_a_footnote_definition() -> None:
    assert (
        v8_findings(
            "## History\n\n- 2026-11-01: Parent.[^proof]\n\n"
            "[^proof]: Supporting detail.\n\n    - a list inside the footnote definition\n"
        )
        == []
    )


def test_v8_skips_history_list_lines_marked_as_footnote_definitions() -> None:
    document = model.parse(
        "knowledge/test.md",
        valid_article("# Example\n\n## History\n\n- This is not a History entry.\n"),
    )
    list_line = next(index for index, line in enumerate(document.lines) if line.startswith("- "))
    footnotes = replace(document.footnotes, definition_lines=frozenset({list_line}))
    document.__dict__["footnotes"] = footnotes
    findings: list[lint.Finding] = []

    lint._check_v8(document, findings)

    assert findings == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "## Status\n\n- Current as of 2026-11-01 in a list item.\n",
            [(9, "V8: sentence with an as-of date must cite a footnote")],
        ),
        (
            "## Status\n\n| Claim | Evidence |\n|---|---|\n"
            "| Fact as of 2026-11-01. | Other cell.[^proof] |\n\n"
            "[^proof]: Alex, 2026-11-01\n",
            [(11, "V8: sentence with an as-of date must cite a footnote")],
        ),
        (
            "## Status\n\n| Claim | Evidence |\n|---|---|\n"
            r"| x \| y as of 2026-11-01 | z[^proof] |" + "\n\n"
            "[^proof]: Alex, 2026-11-01\n",
            [(11, "V8: sentence with an as-of date must cite a footnote")],
        ),
        (
            "## Status\n\n    Current as of 2026-11-01 in indented code.\n"
            "\n```text\nAlso as of 2026-11-02 in a fence.\n```\n",
            [],
        ),
    ],
)
def test_v8_checks_markdown_blocks_and_skips_both_code_block_forms(
    body: str, expected: list[tuple[int, str]]
) -> None:
    assert v8_findings(body) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Current as of 2026-11-01 e.g. one example.[^proof]",
        "Current as of 2026-11-01 i.e. one explanation.[^proof]",
        "Current as of 2026-11-01 vs. another value.[^proof]",
        "Current as of 2026-11-01 etc. more details.[^proof]",
        "Current as of 2026-11-01 cf. the earlier rule.[^proof]",
        "Current as of 2026-11-01 Fig. 2 shows the result.[^proof]",
        "Current as of 2026-11-01 No. 2 is active.[^proof]",
        "Current as of 2026-11-01 in the U.S. today.[^proof]",
        "Current as of 2026-11-01... more detail.[^proof]",
        "Current as of 2026-11-01 at https://example.com/v2.3/path?q=a.b.[^proof]",
        "Version 3.14 is current as of 2026-11-01.[^proof]",
        "Version v2.3.1 is current as of 2026-11-01.[^proof]",
        "Current as of 2026-11-01. [^proof]",
        "Current as of 2026-11-01 from A. Person.[^proof]",
    ],
)
def test_v8_keeps_abbreviations_urls_versions_and_spaced_citations_in_one_sentence(
    text: str,
) -> None:
    assert v8_findings(f"## Status\n\n{text}\n\n[^proof]: Alex, 2026-11-01\n") == []


def test_v8_does_not_borrow_a_later_sentence_citation() -> None:
    assert v8_findings(
        "## Status\n\nCurrent as of 2026-11-01. A later sentence.[^proof]\n\n"
        "[^proof]: Alex, 2026-11-01\n"
    ) == [(9, "V8: sentence with an as-of date must cite a footnote")]


@pytest.mark.parametrize("ending", ["config.", "piano.", "casino.", "plan a.", "Arduino.", "file."])
def test_v8_splits_sentences_after_non_abbreviations(ending: str) -> None:
    assert v8_findings(
        "## Status\n\n"
        f"X as of 2026-11-01 in the {ending} Later fact.[^proof]\n\n"
        "[^proof]: Alex, 2026-11-01\n"
    ) == [(9, "V8: sentence with an as-of date must cite a footnote")]


@pytest.mark.parametrize("entry", ["2026-12-01- y[^proof]", "2026-11-01x y[^proof]"])
def test_v8_rejects_invalid_leading_date_boundaries(entry: str) -> None:
    assert v8_findings(f"## History\n\n- {entry}\n\n[^proof]: Alex, 2026-11-01\n") == [
        (9, "V8: History list entry must start with a YYYY-MM-DD date")
    ]


def test_missing_and_duplicate_h1_findings() -> None:
    assert inspect(valid_article("## Section\n")) == [(1, "error", "no H1")]
    assert inspect(valid_article("# Example\n# Second\n")) == [
        (6, "error", "second H1 (one article, one H1)")
    ]


def test_h1_inside_a_fence_does_not_count() -> None:
    text = valid_article("```markdown\n# Example\n```\n")

    assert inspect(text) == [(1, "error", "no H1")]


@pytest.mark.parametrize(
    ("body", "ending", "expected"),
    [
        (
            f"# Example\n\n{lint.TEMPLATE_PLACEHOLDER}\n",
            "\n",
            ["unfinished page template placeholder"],
        ),
        (
            f"# Example\n\n{lint.EXTRACT_PLACEHOLDER}\n",
            "\n",
            ["unfinished extracted section summary"],
        ),
        (
            f"# Example\n\n{lint.TEMPLATE_PLACEHOLDER}\n{lint.EXTRACT_PLACEHOLDER}\n",
            "\n",
            [
                "unfinished page template placeholder",
                "unfinished extracted section summary",
            ],
        ),
        (
            f"# Example\n\n- {lint.TEMPLATE_PLACEHOLDER}\n  - {lint.EXTRACT_PLACEHOLDER}\n",
            "\n",
            [],
        ),
        (
            f"# Example\n\n| Summary |\n|---|\n| {lint.TEMPLATE_PLACEHOLDER} |\n",
            "\n",
            [],
        ),
        (
            f"# Example\n\n```markdown\n{lint.TEMPLATE_PLACEHOLDER}\n```\n",
            "\n",
            [],
        ),
        (
            f"# Example\n\n    {lint.EXTRACT_PLACEHOLDER}\n",
            "\n",
            [],
        ),
        (
            f"# Example\n\n{lint.TEMPLATE_PLACEHOLDER}\n",
            "\r\n",
            ["unfinished page template placeholder"],
        ),
    ],
)
def test_placeholders_are_errors_only_as_markdown_prose(
    body: str, ending: str, expected: list[str]
) -> None:
    text = valid_article(body).replace("\n", ending)
    document = model.parse("knowledge/test.md", text)

    assert [
        (finding.severity, finding.message)
        for finding in lint.check_document(document)
        if finding.message
        in {"unfinished page template placeholder", "unfinished extracted section summary"}
    ] == [("error", message) for message in expected]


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
    assert lint.fragment_resolves(document, "example")
    assert lint.fragment_resolves(document, "Exact Heading!")
    assert lint.fragment_resolves(document, "exact-heading")
    assert lint.fragment_resolves(document, "Child Heading")
    assert lint.fragment_resolves(document, "child-heading")
    assert not lint.fragment_resolves(document, "Deep Heading")
    assert lint.fragment_resolves(document, "deep-heading")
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


def test_numeric_fragment_can_name_a_heading_slug(tmp_path: Path) -> None:
    target = tmp_path / "knowledge/report.md"
    target.parent.mkdir()
    target.write_text("# Report\n\n## 2024\n", encoding="utf-8")
    source = model.parse("knowledge/source.md", "[Year](report.md#2024)\n")

    assert lint.reference_findings(tmp_path, source, {}) == []


@pytest.mark.parametrize("directory", ["observations/archived", "sources"])
def test_numeric_fragment_can_select_an_immutable_record_section(
    tmp_path: Path, directory: str
) -> None:
    target = tmp_path / directory / "report.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Report\n\n## Summary\n", encoding="utf-8")
    source = model.parse("knowledge/source.md", f"[Summary](../{directory}/report.md#1)\n")

    assert lint.reference_findings(tmp_path, source, {}) == []


@pytest.mark.parametrize("directory", ["sources", "questions/resolved"])
def test_historical_links_skip_only_missing_target_and_anchor_checks(
    tmp_path: Path, directory: str
) -> None:
    root = tmp_path / "content"
    target = root / directory / "report.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Report\n", encoding="utf-8")
    escape = "../" * (directory.count("/") + 2) + "outside.md"
    source = model.parse(
        f"{directory}/source.md",
        f"[Escape]({escape}) [Missing](missing.md) [Anchor](report.md#missing).[^note]\n\n"
        "[^note]: `observations/archived/missing.md#1`\n",
    )

    findings = lint.reference_findings(root, source, {})

    assert [finding.message for finding in findings] == [
        f"local Markdown link escapes content root: {escape}",
        "unresolved footnote observation: observations/archived/missing.md#1",
    ]


@pytest.mark.parametrize(
    ("path", "body", "expected_dates", "crlf"),
    [
        pytest.param(
            "knowledge/table.md",
            "## Status\n\n"
            "| Fact | Value |\n| --- | --- |\n"
            "| Network | Current as of 2020-01-02, e.g. checked |\n\n"
            "- Parent\n  - Nested fact as of 2021-02-03.\n\n"
            "Inline `as of 1900-01-01` is code.\n\n"
            "```text\nCurrent as of 1900-01-02.\n```\n\n"
            "## Open items\n\n- Follow-up as of 2022-03-04.\n",
            ("2020-01-02", "2021-02-03", "2022-03-04"),
            False,
            id="tables-nested-lists-code-abbreviations",
        ),
        pytest.param(
            "knowledge/crlf.md",
            "## Status\n\nCurrent as of 2023-04-05.\n",
            ("2023-04-05",),
            True,
            id="crlf",
        ),
        pytest.param(
            "knowledge/malformed.md",
            "## Status\n\n"
            "Impossible as of 2026-02-30.\n"
            "Non-ISO as of February 3, 2026.\n"
            "Short month as of 2026-2-03.\n",
            (),
            False,
            id="malformed-dates",
        ),
        pytest.param(
            "knowledge/other-sections.md",
            "## Decisions\n\nDecision as of 2010-01-01.\n\n"
            "## Status e.g. NAS\n\nNot the Status section as of 2011-01-01.\n\n"
            "## Related\n\nRelated as of 2012-01-01.\n",
            (),
            False,
            id="other-sections-and-heading-abbreviation",
        ),
        pytest.param(
            "knowledge/code-heading.md",
            "```markdown\n## Status\n\nCurrent as of 2010-01-01.\n```\n",
            (),
            False,
            id="code-heading",
        ),
    ],
)
def test_stale_pages_use_only_valid_as_of_dates_in_status_and_open_items(
    path: str, body: str, expected_dates: tuple[str, ...], crlf: bool
) -> None:
    article = valid_article(f"# Example\n\n{body}")
    if crlf:
        article = article.replace("\n", "\r\n")
    document = model.parse(path, article)

    pages = lint.stale_pages([document], 10)

    assert len(pages) == bool(expected_dates)
    if pages:
        assert tuple(str(entry.date) for entry in pages[0].dates) == expected_dates


def test_stale_pages_count_unique_pages_and_keep_stale_listing_order() -> None:
    documents = [
        model.parse(
            "knowledge/z.md",
            valid_article("# Z\n\n## Status\n\nZ as of 2020-01-01.\n"),
        ),
        model.parse(
            "knowledge/a.md",
            valid_article(
                "# A\n\n## Open items\n\nOld as of 2020-01-01.\n\n"
                "## Status\n\nNew as of 2022-01-01.\n"
            ),
        ),
        model.parse(
            "knowledge/m.md",
            valid_article("# M\n\n## Status\n\nM as of 2021-01-01.\n"),
        ),
    ]

    selected = lint.stale_pages(documents, 2)
    all_pages = lint.stale_pages(documents, 20)
    listed_order = list(
        dict.fromkeys(
            entry.locator.partition("#")[0] for entry in lint.stale_dates(documents, None)
        )
    )

    assert [page.path for page in selected] == ["knowledge/a.md", "knowledge/z.md"]
    assert [str(entry.date) for entry in selected[0].dates] == ["2020-01-01", "2022-01-01"]
    assert [page.path for page in all_pages] == [
        "knowledge/a.md",
        "knowledge/z.md",
        "knowledge/m.md",
    ]
    assert [page.path for page in all_pages] == listed_order
