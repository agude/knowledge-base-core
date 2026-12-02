"""Tests for question front matter and field-aware secret refusal."""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from kb import model, observation, question

WHEN = datetime(2026, 10, 26, 12, 0, 5, tzinfo=UTC)


def test_kind_reads_documents_and_indexed_question_scalars() -> None:
    document = model.parse_front_matter("questions/open/proposal.md", "---\nkind: proposal\n---\n")

    assert question.kind(document) == "proposal"
    assert question.kind({"kind": "proposal"}) == "proposal"
    assert question.kind({}) == "gap"


def test_render_writes_fields_in_contract_order_and_escapes_quoted_values() -> None:
    text = question.render(
        'Say "hi" \\ café',
        'knowledge/infra/owner"s.md',
        "The owner is unknown.",
        "/work/one\\two",
        'fedora"local',
        WHEN,
    )
    assert text == (
        "---\n"
        'title: "Say \\"hi\\" \\\\ café"\n'
        'context: "knowledge/infra/owner\\"s.md"\n'
        "source: session\n"
        'project: "/work/one\\\\two"\n'
        'host: "fedora\\"local"\n'
        "created: 2026-10-26T12:00:05Z\n"
        "---\n"
        "\n"
        "The owner is unknown.\n"
    )


def test_scan_text_maps_findings_to_title_context_and_body_lines() -> None:
    assert question.scan_text("Title", "knowledge/infra", "First.\nSecond.") == (
        "title: Title\ncontext: knowledge/infra\n\nFirst.\nSecond.\n"
    )
    assert question.location(1) == "at title"
    assert question.location(2) == "at context"
    assert question.location(4) == "at body line 1"
    assert question.location(5) == "at body line 2"
    assert question.refusal_lines([("Secret Keyword", 1), ("Private Key", 4)]) == [
        "gap: refused: possible secret (Secret Keyword) at title",
        "gap: refused: possible secret (Private Key) at body line 1",
        "gap: remove or redact it, then run kb gap again",
    ]


def test_the_blank_separator_is_not_a_supplied_field() -> None:
    with pytest.raises(ValueError, match="holds no agent text"):
        question.location(3)


def test_conflict_rendering_round_trips_claim_text_and_source() -> None:
    claims = (
        question.Claim('The owner is "A" = B.', "sources/owners.md#1"),
        question.Claim("The owner is C.", "observations/archived/owner.md#2"),
    )
    text = question.render(
        "Who owns it?",
        "knowledge/home/x.md",
        "The current page says A.",
        "/work",
        "host",
        WHEN,
        target="knowledge/home/x.md#status",
        claims=claims,
    )

    document = model.parse("questions/open/conflict.md", text)

    assert document.scalar("kind") == "conflict"
    assert document.scalar("target") == "knowledge/home/x.md#status"
    assert question.read_claims(document) == claims
    assert '"The owner is \\"A\\" = B."' in text
    assert '"source": "sources/owners.md#1"' in text


def test_proposal_rendering_stores_target_without_a_knowledge_context() -> None:
    text = question.render(
        "Update the project rules",
        None,
        "Add the new repository convention.",
        "/work",
        "host",
        WHEN,
        target="~/Projects/other:AGENTS.md",
        proposal=True,
    )

    assert text == (
        "---\n"
        'title: "Update the project rules"\n'
        "source: session\n"
        'project: "/work"\n'
        'host: "host"\n'
        "created: 2026-10-26T12:00:05Z\n"
        "kind: proposal\n"
        'target: "~/Projects/other:AGENTS.md"\n'
        "---\n\n"
        "Add the new repository convention.\n"
    )


def test_proposal_secret_scan_maps_target_and_body() -> None:
    scanned = question.scan_text("Title", None, "Body.", target="~/Projects/other:AGENTS.md")
    labels = question.scan_labels("~/Projects/other:AGENTS.md", (), has_context=False)

    assert scanned == "title: Title\ntarget: ~/Projects/other:AGENTS.md\n\nBody.\n"
    assert question.location(2, labels) == "at target"
    assert question.location(4, labels) == "at body line 1"
    assert question.refusal_lines([("Private Key", 4)], labels, command="propose") == [
        "propose: refused: possible secret (Private Key) at body line 1",
        "propose: remove or redact it, then run kb propose again",
    ]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("- parent\n  - nested item", "- parent\n  - nested item\n", id="nested-list"),
        pytest.param(
            "| Name | Value |\n| --- | --- |\n| disk | NAS |",
            "| Name | Value |\n| --- | --- |\n| disk | NAS |\n",
            id="table",
        ),
        pytest.param("```python\nprint('NAS')\n```", "```python\nprint('NAS')\n```\n", id="code"),
        pytest.param(
            "Dr. Lee suggests e.g. a review.",
            "Dr. Lee suggests e.g. a review.\n",
            id="abbreviations",
        ),
        pytest.param("First line\r\nSecond line\r\n", "First line\nSecond line\n\n", id="crlf"),
    ],
)
def test_proposal_bodies_keep_markdown_blocks_and_normalize_stdin_line_endings(
    body: str, expected: str
) -> None:
    normalized = observation.read_text(body.encode("utf-8"))
    text = question.render(
        "Proposal",
        None,
        normalized,
        "/work",
        "host",
        WHEN,
        target="/tmp/other/AGENTS.md",
        proposal=True,
    )

    assert text.endswith(expected)


def test_applied_proposal_resolution_records_its_outcome() -> None:
    original = (
        "---\n"
        'title: "Update the project rules"\n'
        "kind: proposal\n"
        'target: "~/Projects/other:AGENTS.md"\n'
        "---\n\nAdd the new convention.\n"
    )

    rendered = question.render_resolution(
        original,
        "applied",
        "Added the rule to the repository guide.",
        None,
        date(2026, 10, 26),
    )

    assert "resolution: applied\n" in rendered
    assert 'applied: "Added the rule to the repository guide."' not in rendered
    assert rendered.endswith(
        "## Resolution (2026-10-26)\n\nAdded the rule to the repository guide.\n"
    )


def test_proposals_do_not_enter_the_disputed_index(tmp_path: Path) -> None:
    questions = tmp_path / "questions" / "open"
    questions.mkdir(parents=True)
    (questions / "conflict.md").write_text(
        "---\ntitle: Actual conflict\nkind: conflict\n"
        "target: knowledge/home.md#status\n---\n\nTwo claims.\n",
        encoding="utf-8",
    )
    (questions / "proposal.md").write_text(
        "---\ntitle: Proposed change\nkind: proposal\n"
        "target: knowledge/home.md#status\n---\n\nChange the page.\n",
        encoding="utf-8",
    )

    assert question.disputed_index(tmp_path) == {"knowledge/home.md#status": ("Actual conflict",)}


@pytest.mark.parametrize(
    ("entry", "valid"),
    [
        pytest.param('{"text": "First", "source": "sources/a.md"}', True, id="object"),
        pytest.param('{"text": "", "source": "sources/a.md"}', False, id="blank-text"),
        pytest.param('{"text": "First", "source": ""}', False, id="blank-source"),
        pytest.param('{"text": "First"}', False, id="missing-source"),
        pytest.param("plain claim", False, id="not-an-object"),
    ],
)
def test_claim_entries_require_text_and_source(entry: str, valid: bool) -> None:
    document = model.parse("question.md", f"---\nclaims:\n  - {entry}\n---\n")

    if valid:
        assert question.read_claims(document) == (question.Claim("First", "sources/a.md"),)
    else:
        with pytest.raises(question.InvalidClaims):
            question.read_claims(document)


def test_conflict_secret_scan_maps_each_claim_field() -> None:
    claims = (question.Claim("Claim text", "sources/evidence.md"),)
    scanned = question.scan_text(
        "Title", "knowledge/home", "Body", target="knowledge/home/x.md#status", claims=claims
    )
    labels = question.scan_labels("knowledge/home/x.md#status", claims)

    assert scanned == (
        "title: Title\ncontext: knowledge/home\ntarget: knowledge/home/x.md#status\n"
        "claim 1 text: Claim text\nclaim 1 source: sources/evidence.md\n\nBody\n"
    )
    assert question.location(4, labels) == "at claim 1 text"
    assert question.location(5, labels) == "at claim 1 source"
    assert question.refusal_lines([("Private Key", 4)], labels) == [
        "gap: refused: possible secret (Private Key) at claim 1 text",
        question.REMOVE,
    ]
