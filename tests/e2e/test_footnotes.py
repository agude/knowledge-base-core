"""Article citations through lint, read, recall, and edit."""

from pathlib import Path

import pytest

from .harness import Kb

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
