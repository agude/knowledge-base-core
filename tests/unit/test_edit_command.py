"""Argument validation for `kb edit supersede`."""

from pathlib import Path

import pytest

from kb import secrets
from kb.commands import edit
from kb.errors import KbError


@pytest.mark.parametrize(
    "target",
    [
        "[Receipt](../../sources/receipt.md)",
        "`observations/archived/20261130T000000-a1b2c3d4.md#1`",
        "Alex, 2026-11-30",
    ],
)
def test_supersede_accepts_each_documented_footnote_target_form(target: str) -> None:
    edit._validate_citation_target("knowledge/projects/example.md", target)


@pytest.mark.parametrize(
    "target",
    [
        "../../sources/receipt.md",
        "[Knowledge page](../other.md)",
        "`questions/open/question.md`",
        "Alex, 2026-02-30",
    ],
)
def test_supersede_rejects_unsupported_footnote_target_forms(target: str) -> None:
    with pytest.raises(KbError, match="--cite TARGET must be"):
        edit._validate_citation_target("knowledge/projects/example.md", target)


def test_supersede_rejects_pending_observations_with_the_archived_path() -> None:
    with pytest.raises(
        KbError,
        match=(
            r"pending footnote observation: observations/pending/20261130T000000-a1b2c3d4.md#1; "
            r"use observations/archived/20261130T000000-a1b2c3d4.md#1"
        ),
    ):
        edit._validate_citation_target(
            "knowledge/projects/example.md",
            "`observations/pending/20261130T000000-a1b2c3d4.md#1`",
        )


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (
            {"--text": "", "--history": "2026-11-30: Updated", "--cite": "x=Alex, 2026-11-30"},
            "supersede text is empty",
        ),
        (
            {
                "--text": "Updated",
                "--history": "2026-11-30: Updated\n## Added heading",
                "--cite": "x=Alex, 2026-11-30",
            },
            "--history must not contain a heading line",
        ),
        (
            {
                "--text": "Updated",
                "--history": "2026-11-30: Updated",
                "--cite": "x=[Source](source.md)\n## Added heading",
            },
            "--cite TARGET must not contain a heading line",
        ),
    ],
)
def test_supersede_argument_errors_name_empty_text_and_heading_lines(
    values: dict[str, str], message: str
) -> None:
    with pytest.raises(KbError, match=message):
        edit._supersede_arguments(values)


@pytest.mark.parametrize("history", ["2026-12-01- y", "2026-11-01x y"])
def test_supersede_rejects_invalid_leading_date_boundaries(history: str) -> None:
    with pytest.raises(KbError, match="--history must start with a valid YYYY-MM-DD date"):
        edit._supersede_arguments(
            {"--text": "Updated", "--history": history, "--cite": "x=Alex, 2026-11-01"}
        )


def test_secret_message_names_supplied_text_and_its_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets, "findings", lambda _directory, _text: [("secret", 3)])

    with pytest.raises(KbError, match=r"possible secret in the supplied text \(secret\) at line 3"):
        edit._scan(tmp_path, "one\ntwo\nthree", source="supplied text")
