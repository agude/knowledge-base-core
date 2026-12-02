"""End-to-end tests for stale-page and explicit-observation batch starts."""

import json
import re
from subprocess import CompletedProcess

import pytest

from .harness import Kb

RUN_RE = re.compile(r"Created batch: ([0-9]{8}T[0-9]{6}-[0-9a-f]{8})\n")


def _run_id(result: CompletedProcess[str]) -> str:
    match = RUN_RE.search(result.stdout)
    assert match is not None, result.stdout
    return match.group(1)


def _write(kb: Kb, path: str, text: str) -> None:
    target = kb.content / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="")


def _commit(kb: Kb, *paths: str) -> None:
    kb.git("add", "--", *paths)
    kb.git("commit", "-q", "-m", "Prepare start-mode fixture", "--", *paths)


def _article(title: str, body: str) -> str:
    return (
        f"---\ntitle: {title}\nupdated: 2026-10-20\n---\n\n# {title}\n\n"
        f"{body}\n\n[^checked]: Alex, 2026-10-26\n"
    )


@pytest.mark.parametrize(
    ("limit", "expected_pages"),
    [
        (2, ["knowledge/a.md", "knowledge/b.md"]),
        (20, ["knowledge/a.md", "knowledge/b.md", "knowledge/c.md"]),
    ],
)
def test_stale_start_selects_oldest_unique_pages_and_next_lists_sections(
    git_kb: Kb, limit: int, expected_pages: list[str]
) -> None:
    kb = git_kb
    _write(
        kb,
        "knowledge/a.md",
        _article(
            "A",
            "## Status\n\nFirst as of 2020-01-01.[^checked]\n\n"
            "Second as of 2023-01-01.[^checked]\n\n"
            "## Open items\n\nFollow-up as of 2021-01-01.[^checked]\n",
        ),
    )
    _write(
        kb,
        "knowledge/b.md",
        _article("B", "## Status\n\nFact as of 2020-06-01.[^checked]\n"),
    )
    _write(
        kb,
        "knowledge/c.md",
        _article("C", "## Status\n\nFact as of 2022-01-01.[^checked]\n"),
    )
    _commit(kb, "knowledge/a.md", "knowledge/b.md", "knowledge/c.md")

    started = kb("curate", "start", "--stale", str(limit), "--no-sync")

    assert started.returncode == 0, started.stderr
    run = _run_id(started)
    manifest = json.loads(
        (kb.content / "observations" / "batches" / f"{run}.json").read_text(encoding="utf-8")
    )
    assert manifest["kind"] == "pages"
    assert manifest["pages"] == expected_pages
    assert manifest["synchronized"] is False

    prompt = kb("curate", "next", run)
    assert prompt.returncode == 0, prompt.stderr
    for page in expected_pages:
        assert f"  {page}\n" in prompt.stdout
    assert "knowledge/a.md#1 | Status | as of 2020-01-01" in prompt.stdout
    assert "knowledge/a.md#1 | Status | as of 2023-01-01" in prompt.stdout
    assert "knowledge/a.md#2 | Open items | as of 2021-01-01" in prompt.stdout
    if limit == 2:
        assert "knowledge/c.md#status" not in prompt.stdout

    page_file = kb.content / "knowledge/a.md"
    page_file.write_text(page_file.read_text(encoding="utf-8") + "\nReviewed.\n", encoding="utf-8")
    finished = kb("curate", "finish", run, "--no-push")
    assert finished.returncode == 0, finished.stderr


def test_stale_start_with_no_dated_pages_succeeds_without_a_batch(git_kb: Kb) -> None:
    result = git_kb("curate", "start", "--stale", "3")

    assert result.returncode == 0
    assert result.stdout == "No dated pages in Status or Open items.\n"
    assert not (git_kb.content / "observations" / "batches").exists()


@pytest.mark.parametrize("identifier", ["request.md", "request", "observations/pending/request.md"])
def test_observation_start_accepts_each_id_form_and_selects_one_member(
    git_kb: Kb, identifier: str
) -> None:
    kb = git_kb
    _write(
        kb,
        "observations/pending/request.md",
        "---\ntitle: Alex request\ncreated: 2026-10-20\n---\n\nPlease update the page.\n",
    )
    _write(
        kb,
        "observations/pending/other.md",
        "---\ntitle: Other\ncreated: 2026-10-21\n---\n\nOther work.\n",
    )
    _commit(kb, "observations/pending/request.md", "observations/pending/other.md")

    started = kb("curate", "start", "--no-sync", "--observation", identifier)

    assert started.returncode == 0, started.stderr
    run = _run_id(started)
    assert "Not synchronized: local batch" in started.stdout
    manifest = json.loads(
        (kb.content / "observations" / "batches" / f"{run}.json").read_text(encoding="utf-8")
    )
    assert [member["filename"] for member in manifest["members"]] == ["request.md"]
    assert manifest["max_bytes"] == manifest["members"][0]["shown_bytes"]
    assert "Input budget:" not in started.stdout


def test_observation_start_opens_a_request_larger_than_the_usual_budget(git_kb: Kb) -> None:
    kb = git_kb
    _write(
        kb,
        "observations/pending/large-request.md",
        "---\ntitle: Large request\ncreated: 2026-10-20\n---\n\n" + "x" * 70_000,
    )
    _commit(kb, "observations/pending/large-request.md")

    started = kb("curate", "start", "--no-sync", "--observation", "large-request")

    assert started.returncode == 0, started.stderr
    run = _run_id(started)
    manifest = json.loads(
        (kb.content / "observations" / "batches" / f"{run}.json").read_text(encoding="utf-8")
    )
    assert [member["filename"] for member in manifest["members"]] == ["large-request.md"]
    assert manifest["members"][0]["shown_bytes"] > 65_536


def test_observation_start_synchronizes_by_default(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _write(
        kb,
        "observations/pending/request.md",
        "---\ntitle: Alex request\ncreated: 2026-10-20\n---\n\nPlease update the page.\n",
    )
    _commit(kb, "observations/pending/request.md")
    kb.git("push", "-q", "origin", "main")

    started = kb("curate", "start", "--observation", "request")

    assert started.returncode == 0, started.stderr
    run = _run_id(started)
    manifest = json.loads(
        (kb.content / "observations" / "batches" / f"{run}.json").read_text(encoding="utf-8")
    )
    assert manifest["synchronized"] is True


def test_start_modes_refuse_while_an_observation_batch_is_open(git_kb: Kb) -> None:
    kb = git_kb
    _write(
        kb,
        "observations/pending/request.md",
        "---\ntitle: Alex request\ncreated: 2026-10-20\n---\n\nPlease update the page.\n",
    )
    _write(
        kb,
        "knowledge/status.md",
        _article("Status", "## Status\n\nCurrent as of 2020-01-01.[^checked]\n"),
    )
    _commit(kb, "observations/pending/request.md", "knowledge/status.md")
    started = kb("curate", "start", "--no-sync", "--observation", "request")
    assert started.returncode == 0, started.stderr

    stale = kb("curate", "start", "--stale", "1")
    another = kb("curate", "start", "--no-sync", "--observation", "request")

    assert stale.returncode == 1
    assert another.returncode == 1
    assert len(list((kb.content / "observations" / "batches").glob("*.json"))) == 1


@pytest.mark.parametrize("action", ["complete", "defer", "drop"])
def test_observation_start_uses_standard_member_transitions_and_finish(
    git_kb: Kb, action: str
) -> None:
    kb = git_kb
    _write(
        kb,
        "observations/pending/request.md",
        "---\ntitle: Alex request\ncreated: 2026-10-20\n---\n\nPlease update the page.\n",
    )
    _commit(kb, "observations/pending/request.md")
    started = kb("curate", "start", "--no-sync", "--observation", "request")
    assert started.returncode == 0, started.stderr
    run = _run_id(started)

    if action == "complete":
        transitioned = kb(
            "curate",
            "complete",
            run,
            "request.md",
            "--disposition",
            "ephemeral",
            "--reason",
            "The request was handled outside the knowledge base.",
        )
    else:
        if action == "drop":
            pending = kb.content / "observations" / "pending" / "request.md"
            pending.unlink()
        transitioned = kb(
            "curate",
            action,
            run,
            "request.md",
            "--reason",
            "Keep this request outcome for the audit trail.",
        )
    assert transitioned.returncode == 0, transitioned.stderr

    finished = kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    assert "Published locally; no origin configured" in finished.stdout
    assert kb.git("status", "--porcelain") == ""


def test_observation_start_refuses_a_transcript_selected_by_triage(git_kb: Kb) -> None:
    kb = git_kb
    _write(
        kb,
        "observations/pending/delegated.md",
        "---\ntitle: Delegated transcript\nsource: session-transcript\n"
        "parent_session: parent\ncreated: 2026-10-20\n---\n\nTranscript.\n",
    )
    _commit(kb, "observations/pending/delegated.md")

    result = kb("curate", "start", "--no-sync", "--observation", "delegated")

    assert result.returncode == 1
    assert "observations/pending/delegated.md is selected by kb curate triage" in result.stderr
    assert not (kb.content / "observations" / "batches").exists()


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [
        ("old", "observations/archived/old.md"),
        ("observations/archived/old.md", "observations/archived/old.md"),
        ("unknown", "pending observation not found"),
        ("request.md", "ambiguous observation"),
    ],
)
def test_observation_start_refuses_archived_unknown_and_ambiguous_ids(
    git_kb: Kb, identifier: str, expected: str
) -> None:
    kb = git_kb
    _write(kb, "observations/archived/old.md", "---\ntitle: Old\n---\n\nArchived.\n")
    _write(
        kb,
        "observations/pending/request.md",
        "---\ntitle: Request\ncreated: 2026-10-20\n---\n\nRequest.\n",
    )
    _write(
        kb,
        "observations/pending/request.md.md",
        "---\ntitle: Second request\ncreated: 2026-10-20\n---\n\nRequest.\n",
    )
    _commit(
        kb,
        "observations/archived/old.md",
        "observations/pending/request.md",
        "observations/pending/request.md.md",
    )

    result = kb("curate", "start", "--no-sync", "--observation", identifier)

    assert result.returncode == 1
    assert expected in result.stderr
    assert not (kb.content / "observations" / "batches").exists()


@pytest.mark.parametrize(
    "arguments",
    [
        ("--stale", "0"),
        ("--stale", "-1"),
        ("--stale", "many"),
        ("--stale", "1", "--observation", "request"),
        ("--stale", "1", "--pages", "knowledge/a.md"),
        ("--stale", "1", "request.md"),
        ("--observation", "request", "--pages", "knowledge/a.md"),
        ("--observation", "request", "request.md"),
        ("--observation", "request", "--max-bytes", "100"),
        ("--pages", "knowledge/a.md", "--max-bytes", "100"),
        ("--pages", "knowledge/a.md", "--max-bytes", "100", "request.md"),
    ],
)
def test_start_rejects_invalid_counts_and_mixed_modes(
    git_kb: Kb, arguments: tuple[str, ...]
) -> None:
    result = git_kb("curate", "start", *arguments)

    assert result.returncode == 1
    if arguments[0] == "--stale" and arguments[1] in {"0", "-1", "many"}:
        assert "Option --stale must be a positive integer" in result.stderr
    else:
        assert result.stderr.startswith("Usage: kb curate start")
