"""Article citations through lint, read, recall, and edit."""

from pathlib import Path

import pytest

from .harness import Kb, link_fixture_pages

ARTICLE = "knowledge/infra/invoice.md"
OBSERVATION = "observations/archived/20261014T205754-bd258adc.md"
HEADER = "---\ntitle: Invoice\nupdated: 2026-10-20\n---\n# Invoice\n\n"
RECEIPT = "[^3gen-paid]: [Receipt](../../sources/2026-10-14-3gen-receipt.md);\n"
STATUS = "## Status\n\nThe invoice is paid in full as of 2026-10-14.[^3gen-paid]\n"
HISTORY = "## History\n\nPrevious invoice audit.[^audit]\n"
AUDIT = "[^audit]: Alex, 2026-10-13\n"


def _write(kb: Kb, path: str, text: str) -> Path:
    target = kb.content / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


@pytest.mark.parametrize("fragment", ["03", "payment-confirmation", None])
def test_receipt_and_observation_are_valid_citations(git_kb: Kb, fragment: str | None) -> None:
    suffix = f"#{fragment}" if fragment is not None else ""
    locator = OBSERVATION + suffix
    definition = RECEIPT + f"    observation `{locator}`.\n"
    _write(git_kb, ARTICLE, HEADER + STATUS + "\n" + HISTORY + "\n" + definition + AUDIT)
    _write(git_kb, "sources/2026-10-14-3gen-receipt.md", "# Receipt\n")
    _write(
        git_kb,
        OBSERVATION,
        "# Payment\n\n## Inquiry\n\n## Invoice\n\n## Payment confirmation\n\nPayment received.\n",
    )

    link_fixture_pages(git_kb)
    linted = git_kb("lint", ARTICLE)
    assert linted.returncode == 0, linted.stdout + linted.stderr
    assert linted.stdout == "Lint: 0 errors, 0 warnings in 1 file(s)\n"
    observation = git_kb("read", locator)
    assert observation.returncode == 0, observation.stderr
    if fragment is not None:
        assert "Payment received." in observation.stdout

    status = git_kb("read", ARTICLE + "#1")
    assert status.returncode == 0, status.stderr
    assert status.stdout.endswith(STATUS + "\n" + definition)
    history = git_kb("read", ARTICLE + "#2")
    assert history.returncode == 0, history.stderr
    assert history.stdout.endswith(HISTORY + "\n" + AUDIT)

    recalled = git_kb("recall", "paid invoice", "--in", ARTICLE, "--limit", "1", "--no-sessions")
    assert recalled.returncode == 0, recalled.stderr
    assert STATUS + "\n" + definition in recalled.stdout
    assert AUDIT not in recalled.stdout


def test_lint_reports_footnote_errors_at_their_source_lines(git_kb: Kb) -> None:
    _write(git_kb, OBSERVATION, "# Payment\n\n## Payment confirmation\n")
    _write(
        git_kb,
        ARTICLE,
        HEADER + "## Status\n\nPaid.[^missing] Also paid.[^used]\n\n"
        "[^unused]: Alex, 2026-10-13\n"
        "[^used]: [Receipt](../../sources/missing.md)\n"
        f"    `{OBSERVATION}#4` and `{OBSERVATION}#missing-slug`\n"
        "    `observations/archived/missing.md` and `observations/../knowledge/infra/invoice.md`\n"
        "[^used]: Alex, 2026-10-14\n",
    )

    link_fixture_pages(git_kb)
    result = git_kb("lint", ARTICLE)

    assert result.returncode == 1
    for line, finding in [
        (9, "undefined footnote [^missing]"),
        (11, "unused footnote [^unused]"),
        (12, "missing local Markdown link target: ../../sources/missing.md"),
        (13, f"unresolved footnote observation: {OBSERVATION}#4"),
        (13, f"unresolved footnote observation: {OBSERVATION}#missing-slug"),
        (14, "unresolved footnote observation: observations/archived/missing.md"),
        (14, "unresolved footnote observation: observations/../knowledge/infra/invoice.md"),
        (15, "duplicate footnote [^used]"),
    ]:
        assert f"{ARTICLE}:{line}: error: {finding}\n" in result.stdout
    assert result.stdout.endswith("Lint: 8 errors, 0 warnings in 1 file(s)\n")


def test_lint_reports_observation_locator_inside_multiline_inline_code(git_kb: Kb) -> None:
    path = "knowledge/multiline-footnote.md"
    _write(
        git_kb,
        path,
        "---\ntitle: Multiline footnote\nupdated: 2026-11-30\n---\n"
        "# Multiline footnote\n\nClaim.[^1]\n\n"
        "[^1]: See `\nobservations/archived/missing.md#s`\n",
    )

    result = git_kb("lint", path)

    assert result.returncode == 1
    assert f"{path}:" in result.stdout
    assert "unresolved footnote observation: observations/archived/missing.md#s" in result.stdout


def test_replace_move_and_remove_keep_shared_footnotes_at_end(git_kb: Kb) -> None:
    shared = "[^shared]: Alex, 2026-10-12\n"
    first = "## First\n\nFirst.[^shared]\n"
    last = "## Last\n\nLast.[^shared][^audit]\n"
    article = _write(git_kb, ARTICLE, HEADER + first + "\n" + last + "\n" + shared + AUDIT)

    # Echo a definition as printed by read and add a new citation.
    extra = "[^extra]: Alex, 2026-10-14\n"
    replaced = git_kb(
        "edit",
        "replace",
        ARTICLE + "#2",
        stdin="## Last\n\nRevised.[^shared][^extra]\n\n" + shared + "\n" + extra,
    )
    assert replaced.returncode == 0, replaced.stderr
    assert replaced.stdout == f"Edited: {ARTICLE}\n  {ARTICLE}#2 | Last\n"
    assert article.read_text(encoding="utf-8") == (
        HEADER + first + "\n## Last\n\nRevised.[^shared][^extra]\n\n" + shared + "\n" + extra
    )

    moved = git_kb("edit", "move", ARTICLE + "#2", "--before", "1")
    assert moved.returncode == 0, moved.stderr
    assert article.read_text(encoding="utf-8").endswith(first + "\n" + shared + "\n" + extra)

    removed = git_kb("edit", "remove", ARTICLE + "#1")
    assert removed.returncode == 0, removed.stderr
    assert article.read_text(encoding="utf-8") == HEADER + first + "\n" + shared

    removed = git_kb("edit", "remove", ARTICLE + "#1")
    assert removed.returncode == 0, removed.stderr
    assert article.read_text(encoding="utf-8") == HEADER.rstrip() + "\n"


@pytest.mark.parametrize("item", ["    Continued.[^shared]", "    - Nested.[^shared]"])
@pytest.mark.parametrize("verb", ["remove", "replace"])
def test_edits_keep_footnotes_used_in_list_items(git_kb: Kb, item: str, verb: str) -> None:
    note = "[^shared]: Shared source.\n"
    article = _write(
        git_kb,
        ARTICLE,
        HEADER + "## First\n\nFirst.[^shared]\n\n## List\n\n- Item\n\n" + item + "\n\n" + note,
    )

    before = git_kb("lint", ARTICLE)
    result = git_kb(
        "edit",
        verb,
        ARTICLE + "#1",
        stdin="## First\n\nReplaced.\n" if verb == "replace" else None,
    )
    assert result.returncode == 0, result.stderr
    assert article.read_text(encoding="utf-8").endswith(item + "\n\n" + note)
    assert before.returncode == 0, before.stdout
    after = git_kb("lint", ARTICLE)
    assert after.returncode == 0, after.stdout


def test_lazy_definition_is_checked_read_and_moved_with_its_body(git_kb: Kb) -> None:
    note = f"[^a]: Receipt\nSee observation `{OBSERVATION}#1`.\n"
    retained = "## Status\n\nPaid.[^a]\n"
    article = _write(
        git_kb, ARTICLE, HEADER + retained + "\n" + note + "\n## Other\n\nOther prose.\n"
    )

    missing = git_kb("lint", ARTICLE)
    assert missing.returncode == 1
    assert (
        f"{ARTICLE}:12: error: unresolved footnote observation: {OBSERVATION}#1" in missing.stdout
    )
    _write(git_kb, OBSERVATION, "# Payment\n\n## Confirmation\n\nPaid.\n")
    assert git_kb("lint", ARTICLE).returncode == 0
    assert git_kb("read", ARTICLE + "#1").stdout.endswith(retained + "\n" + note)
    result = git_kb("edit", "replace", ARTICLE + "#2", stdin="## Other\n\nRevised.\n")
    assert result.returncode == 0, result.stderr
    assert article.read_text(encoding="utf-8") == (
        HEADER + retained + "\n## Other\n\nRevised.\n\n" + note
    )


@pytest.mark.parametrize("label", ["shared", "SHARED"])
def test_supplied_definition_updates_a_shared_citation(git_kb: Kb, label: str) -> None:
    first = "## First\n\nFirst.[^shared]\n"
    second = "## Second\n\nSecond.[^shared]\n"
    original = HEADER + first + "\n" + second + "\n[^shared]: Original source.\n"
    article = _write(git_kb, ARTICLE, original)
    note = f"[^{label}]: Updated source.\n"

    result = git_kb("edit", "replace", ARTICLE + "#2", stdin=second + "\n" + note)
    assert result.returncode == 0, result.stderr
    assert article.read_text(encoding="utf-8") == HEADER + first + "\n" + second + "\n" + note
    assert git_kb("read", ARTICLE + "#1").stdout.endswith(first + "\n" + note)


@pytest.mark.parametrize(
    "verb, options, heading",
    [
        ("append", (), ""),
        ("insert", ("--after", "1"), "## Added\n\n"),
    ],
)
def test_insert_and_append_accept_supplied_definitions(
    git_kb: Kb, verb: str, options: tuple[str, ...], heading: str
) -> None:
    note = "[^added]: New source.\n"
    # Put the definition before another writer paragraph to exercise span and spacing.
    writer = heading + "Added.[^added]\n\n" + note + "\nMore prose.\n"
    article = _write(git_kb, ARTICLE, HEADER + "## First\n\nOriginal.\n")

    args = (ARTICLE, *options) if verb == "insert" else (ARTICLE + "#1",)
    result = git_kb("edit", verb, *args, stdin=writer)

    assert result.returncode == 0, result.stderr
    assert article.read_text(encoding="utf-8") == (
        HEADER + "## First\n\nOriginal.\n\n" + heading + "Added.[^added]\n\nMore prose.\n\n" + note
    )
    assert result.stdout.endswith(f"  {ARTICLE}#{'2 | Added' if heading else '1 | First'}\n")


def test_top_and_h3_citations_and_whole_file_read_after_edit(git_kb: Kb) -> None:
    lead = "# Invoice\n\nTop.[^lead]\n"
    h3 = "### Detail\n\nDetail.[^detail]\n"
    notes = "[^lead]: Lead source.\n[^detail]: Detail source.\n"
    original = HEADER.split("# Invoice")[0] + lead + "\n## Group\n\n" + h3
    article = _write(git_kb, ARTICLE, original + "\n## Other\n\nOther prose.\n\n" + notes)

    result = git_kb("edit", "remove", ARTICLE + "#2")
    assert result.returncode == 0, result.stderr
    assert article.read_text(encoding="utf-8") == original + "\n" + notes
    assert git_kb("read", ARTICLE + "#top").stdout.endswith(lead + "\n[^lead]: Lead source.\n")
    assert git_kb("read", ARTICLE + "#1.1").stdout.endswith(h3 + "\n[^detail]: Detail source.\n")
    whole = git_kb("read", ARTICLE)
    assert whole.returncode == 0, whole.stderr
    assert f"{ARTICLE}#1.1 | Detail" in whole.stdout
    assert whole.stdout.endswith(lead + "\n[^lead]: Lead source.\n")
    assert "[^detail]:" not in whole.stdout


def test_curation_cites_the_archived_path_before_and_after_publication(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    filename = "invoice-proof.md"
    pending = f"observations/pending/{filename}"
    archived = f"observations/archived/{filename}"
    _write(kb, pending, "---\ntitle: Proof\ncreated: 2026-10-24\n---\n\n## Evidence\n\nPaid.\n")
    _write(kb, ARTICLE, HEADER + "## Status\n\nAwaiting confirmation.\n")
    kb.git("add", "--", pending, ARTICLE)
    kb.git("commit", "-m", "Prepare invoice fixture")

    started = kb("curate", "start", "--no-sync", "--max-bytes", "100000", filename)
    assert started.returncode == 0, started.stderr
    run = started.stdout.split("Created batch: ", 1)[1].splitlines()[0]
    replacement = "## Status\n\nPaid.[^proof]\n\n"
    edited = kb(
        "edit", "replace", ARTICLE + "#1", stdin=replacement + f"[^proof]: `{archived}#1`\n"
    )
    assert edited.returncode == 0, edited.stderr
    bad = kb("edit", "replace", ARTICLE + "#1", stdin=replacement + f"[^proof]: `{pending}#1`\n")
    assert bad.returncode == 1
    assert f"use {archived}#1" in bad.stderr
    invalid = kb(
        "edit", "replace", ARTICLE + "#1", stdin=replacement + f"[^proof]: `{archived}#2`\n"
    )
    assert invalid.returncode == 1
    assert f"unresolved footnote observation: {archived}#2" in invalid.stderr
    assert kb("lint", ARTICLE).returncode == 0

    completed = kb(
        "curate", "complete", run, filename, "--disposition", "incorporated", ARTICLE + "#status"
    )
    assert completed.returncode == 0, completed.stderr
    assert not (kb.content / pending).exists()
    assert (kb.content / archived).is_file()
    assert kb("lint", ARTICLE).returncode == 0
    finished = kb("curate", "finish", run)
    assert finished.returncode == 0, finished.stderr
    assert kb("lint", ARTICLE).returncode == 0


def test_lint_suggests_the_archived_locator_for_a_pending_citation(git_kb: Kb) -> None:
    pending = OBSERVATION.replace("/archived/", "/pending/")
    _write(git_kb, pending, "# Payment\n\n## Confirmation\n\nPaid.\n")
    _write(git_kb, ARTICLE, HEADER + "Paid.[^a]\n\n" + f"[^a]: `{pending}#1`\n")

    result = git_kb("lint", ARTICLE)

    assert result.returncode == 1
    assert (
        f"{ARTICLE}:9: error: pending footnote observation: {pending}#1; use {OBSERVATION}#1"
        in (result.stdout)
    )


def test_lint_checks_the_archive_when_both_observation_copies_exist(git_kb: Kb) -> None:
    _write(git_kb, OBSERVATION, "# Payment\n\n## Confirmation\n\nPaid.\n")
    _write(
        git_kb,
        OBSERVATION.replace("/archived/", "/pending/"),
        "# Payment\n\n## Draft\n\n## Unarchived section\n",
    )
    _write(git_kb, ARTICLE, HEADER + "Paid.[^a]\n\n" + f"[^a]: `{OBSERVATION}#2`\n")

    result = git_kb("lint", ARTICLE)

    assert result.returncode == 1
    assert f"unresolved footnote observation: {OBSERVATION}#2" in result.stdout
