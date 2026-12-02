"""Tests for kb recall over curated knowledge: the answer text, scope, and command output."""

import shutil
from datetime import date
from pathlib import Path

import pytest

from kb import corpus, evidence, search, token_cache
from kb.commands import recall
from kb.context import Context
from kb.entries import Entry
from kb.errors import KbError
from kb.model import Document, parse

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "content"
TODAY = date(2026, 10, 26)


@pytest.fixture
def context(tmp_path: Path) -> Context:
    root = tmp_path / "content"
    shutil.copytree(FIXTURE, root)
    return Context(root=root.resolve(), today=TODAY)


def write_document(root: Path, relative: str, text: str) -> None:
    """Write one synthetic Markdown file into the isolated content fixture."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_no_match_is_one_line(context: Context) -> None:
    assert recall.answer(context, ["quantum", "zebra"], 3, None) == (
        'No curated knowledge matches "quantum zebra".\n'
    )


def test_results_are_printed_in_full_up_to_the_limit(context: Context) -> None:
    text = recall.answer(context, ["nas", "restart", "order"], 1, None)
    assert text.startswith("knowledge/infra/nas.md#1 | Restart order | updated 2026-10-15")
    assert "knowledge/infra/syncthing.md#2" not in text.split("Also relevant:")[0]
    assert text.endswith(
        "Also relevant:\n  knowledge/infra/syncthing.md#2 | Restart order\n"
        "Uncurated (pending, not yet verified):\n"
        "  observations/pending/20261024T094659-8d6fecbe.md | 2026-10-24 | observation | "
        "NAS restart after the update\n"
        "From sessions (raw, unverified, may be superseded):\n"
        "  observations/archived/20260903T120000-c3d4e5f6.md | 2026-09-03 | "
        "After the outage, what order should the services start in?\n"
        "Read with: kb read <locator>\n"
    )


def test_curated_hits_search_only_pending_observations_and_open_questions(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = corpus.markdown_files
    searched: list[str] = []

    def track_directories(root: Path, directory: str) -> list[str]:
        searched.append(directory)
        return original(root, directory)

    monkeypatch.setattr(corpus, "markdown_files", track_directories)
    text = recall.answer(context, ["backup", "disk"], 3, None, sessions=False)
    assert "knowledge/infra/backups.md#top" in text
    assert "questions/open/20261001T090000-bbbb2222.md" in text
    assert "observations/archived" not in searched
    assert "questions/resolved" not in searched


def test_curated_evidence_uses_one_combined_five_row_cap(context: Context) -> None:
    write_document(
        context.root,
        "knowledge/orchid.md",
        "---\ntitle: Orchid circuit\n---\n\nOrchid circuit reference.\n",
    )
    for index in range(3):
        write_document(
            context.root,
            f"observations/pending/orchid-{index}.md",
            f"---\ntitle: Orchid circuit note {index}\ncreated: 2026-10-2{index}\n---\n\nOrchid circuit observation.\n",
        )
        write_document(
            context.root,
            f"questions/open/orchid-{index}.md",
            f"---\ntitle: Orchid circuit question {index}\ncontext: infra\ncreated: 2026-10-2{index}\n---\n\nOrchid circuit question.\n",
        )
    write_document(
        context.root,
        "observations/archived/orchid.md",
        "---\ntitle: Orchid circuit archive\ncreated: 2026-10-20\n---\n\nOrchid circuit archive.\n",
    )
    write_document(
        context.root,
        "questions/resolved/orchid.md",
        "---\ntitle: Orchid circuit resolved\ncontext: infra\ncreated: 2026-10-20\n---\n\nOrchid circuit resolved.\n",
    )

    text = recall.answer(context, ["orchid", "circuit"], 3, None)
    rows = text.split("Uncurated (pending, not yet verified):\n", 1)[1].splitlines()
    evidence_rows = [row for row in rows if row.startswith("  ")]
    assert len(evidence_rows) == 5
    assert all("observations/pending/" in row or "questions/open/" in row for row in evidence_rows)


def test_a_top_result_prints_the_top_lines_with_its_article_status(context: Context) -> None:
    text = recall.answer(context, ["nas", "runs", "traefik"], 3, None)
    assert text.splitlines()[0] == ("knowledge/infra/nas.md#top | NAS | updated 2026-10-15")
    assert "# NAS" in text.splitlines()


def test_scope_limits_results_to_a_file_or_directory(context: Context) -> None:
    text = recall.answer(context, ["nas", "restart", "order"], 3, "knowledge/infra/syncthing.md")
    assert "nas.md" not in text
    assert text.startswith("knowledge/infra/syncthing.md#2")
    directory = recall.answer(context, ["nas", "restart", "order"], 3, "knowledge/infra")
    assert "knowledge/infra/syncthing.md#2" in directory


def test_scope_keeps_conflicts_whose_question_context_is_outside_scope(
    context: Context,
) -> None:
    article = "knowledge/infra/cobalt-router.md"
    write_document(
        context.root,
        article,
        "---\ntitle: Cobalt router\nupdated: 2026-10-20\n---\n\n"
        "# Cobalt router\n\n## Owner\n\nThe cobalt router owner is unresolved.\n",
    )
    write_document(
        context.root,
        "knowledge/other/index.md",
        "---\ntitle: Other\nupdated: 2026-10-20\n---\n\n# Other\n",
    )
    write_document(
        context.root,
        "questions/open/cobalt-owner.md",
        "---\ntitle: Cobalt owner conflict\ncontext: knowledge/other\n"
        "kind: conflict\ntarget: knowledge/infra/cobalt-router.md#owner\n---\n\n"
        "The question belongs to another area.\n",
    )

    text = recall.answer(
        context, ["cobalt", "router", "owner"], 3, "knowledge/infra", sessions=False
    )

    assert "Disputed: Cobalt owner conflict" in text
    assert "cobalt-owner.md" not in text


def test_batched_locator_ranking_matches_independent_recall_queries(context: Context) -> None:
    queries = (["nas", "restart", "order"], ["firmware", "update"], ["backup", "disk"])

    batched = recall.ranked_locators_for_queries(context.root, queries, limit=3)
    independent = [recall.ranked_locators(context.root, query)[:3] for query in queries]

    assert batched == independent


def test_sources_documents_are_curated_results(context: Context) -> None:
    text = recall.answer(context, ["firmware", "update"], 3, None)
    assert text.splitlines()[0] == (
        "sources/vendor-guide.md#1 | Firmware update | source, synced 2026-09-01"
    )


def test_the_run_writes_the_answer(
    monkeypatch: pytest.MonkeyPatch, context: Context, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KB_CONTENT", str(context.root))
    monkeypatch.setenv("KB_TODAY", TODAY.isoformat())
    assert recall.run(["quantum", "zebra"]) == 0
    assert capsys.readouterr().out == 'No curated knowledge matches "quantum zebra".\n'


def test_run_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert recall.run(["--help"]) == 0
    assert capsys.readouterr().out.startswith("Usage: kb recall QUERY... [--limit N] [--in PATH]")


def test_run_without_a_query_prints_usage() -> None:
    with pytest.raises(KbError, match=r"^Usage: kb recall QUERY"):
        recall.run(["--limit", "2"])


@pytest.mark.parametrize("value", ["0", "many"])
def test_run_validates_the_limit(value: str) -> None:
    with pytest.raises(KbError, match=r"^Option --limit must be a positive integer$"):
        recall.run(["--limit", value, "nas"])


def test_run_reports_a_scope_that_does_not_exist(
    monkeypatch: pytest.MonkeyPatch, context: Context
) -> None:
    monkeypatch.setenv("KB_CONTENT", str(context.root))
    with pytest.raises(KbError, match=r"^kb recall: no such path: knowledge/nope$"):
        recall.run(["--in", "knowledge/nope", "nas"])


def test_scope_is_resolved_from_the_content_root(
    monkeypatch: pytest.MonkeyPatch, context: Context, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KB_CONTENT", str(context.root))
    monkeypatch.setenv("KB_TODAY", TODAY.isoformat())
    assert recall.run(["--in", "infra", "nas", "restart", "order"]) == 0
    assert capsys.readouterr().out.startswith("knowledge/infra/nas.md#1 | Restart order")


def test_no_curated_match_lists_the_evidence_under_a_label(context: Context) -> None:
    text = recall.answer(context, ["outage", "start", "services", "order"], 3, None)
    lines = text.splitlines()
    assert lines[0] == 'No curated knowledge matches "outage start services order".'
    assert lines[1] == "Evidence:"
    assert lines[-1] == "Read with: kb read <locator>"


def test_evidence_lines_pad_each_column_to_its_widest_entry() -> None:
    items = [
        evidence.Item("a.md", date(2026, 1, 1), "observation", "One", 1.0, None),
        evidence.Item("longer/name.md", date(2026, 1, 2), "transcript", "Two", 1.0, None),
    ]
    assert evidence.format_rows(items) == [
        "  " + "a.md".ljust(14) + " | 2026-01-01 | observation | One",
        "  " + "longer/name.md" + " | 2026-01-02 | " + "transcript ".ljust(11) + " | Two",
    ]


def test_uncurated_pending_items_follow_curated_results(context: Context) -> None:
    text = recall.answer(context, ["nas", "restart", "order"], 3, None)
    assert text.endswith(
        "Uncurated (pending, not yet verified):\n"
        "  observations/pending/20261024T094659-8d6fecbe.md | 2026-10-24 | observation | "
        "NAS restart after the update\n"
        "From sessions (raw, unverified, may be superseded):\n"
        "  observations/archived/20260903T120000-c3d4e5f6.md | 2026-09-03 | "
        "After the outage, what order should the services start in?\n"
        "Read with: kb read <locator>\n"
    )


def test_each_kind_of_evidence_is_labelled(context: Context) -> None:
    text = recall.answer(context, ["disk", "owner", "listed"], 3, None)
    assert "questions/open/20261001T090000-bbbb2222.md | 2026-10-01 | open question" in text
    resolved = recall.answer(context, ["keep", "answer", "described"], 3, None)
    assert "resolved question" in resolved


def test_evidence_is_limited_to_the_scope(context: Context) -> None:
    inside = recall.answer(context, ["label", "printer", "driver"], 3, "observations/archived")
    assert "observation | Old label printer note" in inside
    outside = recall.answer(context, ["label", "printer", "driver"], 3, "knowledge")
    assert outside == 'No curated knowledge matches "label printer driver".\n'


@pytest.mark.parametrize(
    ("scope", "words", "allowed_prefix", "expected_locator"),
    [
        (
            "knowledge/infra",
            ["backup", "disk"],
            "questions/",
            "questions/open/20261001T090000-bbbb2222.md",
        ),
        (
            "knowledge/infra",
            ["disk", "owner", "listed"],
            "questions/",
            "questions/open/20261001T090000-bbbb2222.md",
        ),
        (
            "questions/open",
            ["disk", "owner", "listed"],
            "questions/open/",
            "questions/open/20261001T090000-bbbb2222.md",
        ),
        (
            "observations/archived",
            ["label", "printer", "driver"],
            "observations/archived/",
            "observations/archived/20260615T083000-9a8b7c6d.md",
        ),
        (
            "observations/pending/20261024T094659-8d6fecbe.md",
            ["firmware", "upgrade", "plex"],
            "observations/pending/20261024T094659-8d6fecbe.md",
            "observations/pending/20261024T094659-8d6fecbe.md",
        ),
    ],
)
def test_scoped_recall_does_not_read_excluded_evidence(
    context: Context,
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    words: list[str],
    allowed_prefix: str,
    expected_locator: str,
) -> None:
    original_read = corpus.read_document
    read_paths: list[str] = []

    def read_selected(root: Path, path: str) -> Document:
        if path.startswith(("observations/", "questions/")) and not path.startswith(allowed_prefix):
            raise KbError(f"cannot read excluded evidence: {path}")
        read_paths.append(path)
        return original_read(root, path)

    monkeypatch.setattr(corpus, "read_document", read_selected)
    text = recall.answer(context, words, 3, scope)
    assert expected_locator in text
    assert len(read_paths) == len(set(read_paths))


def cached(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Entry]]:
    """Write files under a fresh content root, and return its root and their cache entries."""
    root = tmp_path / "content"
    for relpath, text in files.items():
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    loaded = token_cache.load(root, sorted(files))
    return root, [loaded[relpath] for relpath in sorted(files)]


def test_ranked_evidence_is_newest_first_among_equal_scores(tmp_path: Path) -> None:
    root, entries = cached(
        tmp_path,
        {
            "observations/pending/a.md": "---\ntitle: alpha beta\ncreated: 2026-01-01T00:00:00Z\n---\nText.\n",
            "observations/pending/b.md": "---\ntitle: alpha beta\ncreated: 2026-02-01T00:00:00Z\n---\nText.\n",
        },
    )
    items = evidence.select(
        entries, ["alpha", "beta"], None, None, None, 5, corpus.Documents(root).read
    )
    assert [item.path for item in items] == [
        "observations/pending/b.md",
        "observations/pending/a.md",
    ]


def test_kind_and_date_follow_the_file_and_its_front_matter(tmp_path: Path) -> None:
    _, entries = cached(
        tmp_path,
        {
            "observations/archived/t.md": "---\nsource: session-transcript\ncreated: 2026-03-04T05:06:07Z\n---\n",
            "observations/archived/u.md": "---\ncreated: not a date\n---\n",
            "questions/resolved/q.md": "",
        },
    )
    transcript, untagged, question = entries
    assert evidence.evidence_kind(transcript.path, transcript.scalars.get("source")) == "transcript"
    assert evidence.created_date_of(transcript.scalars.get("created")) == date(2026, 3, 4)
    assert evidence.evidence_kind(untagged.path, untagged.scalars.get("source")) == "observation"
    assert evidence.created_date_of(untagged.scalars.get("created")) is None
    assert (
        evidence.evidence_kind(question.path, question.scalars.get("source")) == "resolved-question"
    )
    assert evidence.created_date(
        parse("observations/archived/u.md", "---\ncreated: 2026-03-04\n---\n")
    ) == date(2026, 3, 4)


def test_transcript_text_is_an_excerpt_and_other_text_is_the_title(tmp_path: Path) -> None:
    root, entries = cached(
        tmp_path,
        {
            "observations/archived/t.md": "---\ntitle: Session\nsource: session-transcript\n---\nThe outage ended.\n",
            "observations/archived/n.md": "---\ntitle: " + "T" * 100 + " alpha\n---\n",
        },
    )
    note, transcript = entries
    reader = corpus.Documents(root).read
    transcript_item = evidence.select(
        [transcript], search.query_terms(("outage",)), None, None, None, 5, reader
    )[0]
    assert transcript_item.text == "The outage ended."
    note_item = evidence.select([note], ["alpha"], None, None, None, 5, reader)[0]
    assert note_item.text == "T" * 69 + "..."


@pytest.mark.parametrize("limit", [1, 2])
def test_recall_marks_a_superseded_record_in_results_and_follow_ups(
    context: Context, limit: int
) -> None:
    replacement = "sources/replacement.md"
    write_document(
        context.root,
        replacement,
        "---\ntitle: Calibrator\nsynced: 2026-10-26\n---\n\n## Calibrator\n\nCalibrator.\n",
    )
    write_document(
        context.root,
        "sources/prior.md",
        f"---\ntitle: Device\nsynced: 2026-10-01\nsuperseded_by: {replacement}\n---\n\n"
        "## Procedure\n\nThe calibrator needs a replacement spring.\n",
    )

    text = recall.answer(context, ["calibrator"], limit, "sources", sessions=False)

    assert f"superseded by {replacement}" in text
    assert ("Also relevant:" in text) is (limit == 1)
    line = next(line for line in text.splitlines() if line.lstrip().startswith("sources/prior.md#"))
    assert line.endswith(f" | superseded by {replacement}")
    assert line.startswith("  ") is (limit == 1)
