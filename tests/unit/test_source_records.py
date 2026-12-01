"""Source record rendering and the exact edit allowed by V5."""

from collections.abc import Callable

import pytest

from kb import model, source_records

RECORD = (
    "---\n"
    'title: "Research note"\n'
    "date: 2026-10-01\n"
    'origin: "Vendor documentation"\n'
    "synced: 2026-10-26\n"
    "---\n"
    "\n"
)


@pytest.mark.parametrize(
    ("case", "body"),
    [
        ("nested lists", "- outer\n  - nested\n    - deeply nested\n"),
        ("table", "| Field | Value |\n| --- | --- |\n| mode | automatic |\n"),
        (
            "code",
            "```yaml\nsuperseded_by: sources/fake.md\n---\n```\n\n    indented code\n",
        ),
        ("abbreviations", "Dr. Smith used U.S. units, e.g. inches, etc.\n"),
        (
            "CRLF",
            "Nested:\r\n  - item\r\n\r\n| A | B |\r\n| - | - |\r\n\r\n`e.g.`\r\n",
        ),
    ],
)
def test_v5_accepts_only_the_superseded_by_addition_and_preserves_body(
    case: str, body: str
) -> None:
    previous_text = RECORD.replace("\n", "\r\n") + body if case == "CRLF" else RECORD + body
    previous = previous_text.encode("utf-8")
    current_text = model.edit_front_matter(previous_text, "superseded_by", "sources/new.md")

    assert source_records.only_adds_superseded_by(previous, current_text.encode("utf-8")), case
    assert model.parse_front_matter("sources/record.md", current_text).scalar("superseded_by") == (
        "sources/new.md"
    )
    assert current_text.endswith(body)


def test_v5_accepts_the_field_when_it_is_inserted_elsewhere_in_front_matter() -> None:
    previous_text = RECORD + "A dated fact.\n"
    current_text = previous_text.replace(
        'title: "Research note"\n',
        'title: "Research note"\nsuperseded_by: sources/new.md\n',
    )

    assert source_records.only_adds_superseded_by(
        previous_text.encode("utf-8"), current_text.encode("utf-8")
    )


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda text: text.replace("A dated fact.\n", "A changed fact.\n"), id="body"),
        pytest.param(
            lambda text: model.edit_front_matter(text, "synced", "2026-10-27"), id="synced"
        ),
        pytest.param(
            lambda text: model.edit_front_matter(text, "origin", "New origin"), id="origin"
        ),
        pytest.param(lambda text: model.edit_front_matter(text, "title", "New title"), id="title"),
        pytest.param(
            lambda text: model.edit_front_matter(text, "supersedes", "sources/old.md"),
            id="extra-field",
        ),
    ],
)
def test_v5_rejects_body_and_other_front_matter_changes(change: Callable[[str], str]) -> None:
    previous_text = RECORD + "A dated fact.\n"
    current_text = model.edit_front_matter(previous_text, "superseded_by", "sources/new.md")
    changed_text = change(current_text)

    assert not source_records.only_adds_superseded_by(
        previous_text.encode("utf-8"), changed_text.encode("utf-8")
    )


def test_v5_rejects_changing_a_superseded_by_field_that_already_exists() -> None:
    previous_text = model.edit_front_matter(RECORD, "superseded_by", "sources/old.md")
    current_text = model.edit_front_matter(previous_text, "superseded_by", "sources/new.md")

    assert not source_records.only_adds_superseded_by(
        previous_text.encode("utf-8"), current_text.encode("utf-8")
    )


@pytest.mark.parametrize(
    ("previous", "current"),
    [
        (b"not front matter\n", b"---\ntitle: New\nsuperseded_by: sources/new.md\n---\nbody\n"),
        (RECORD.encode(), b"---\ntitle: New\nsuperseded_by: sources/new.md\n"),
        (RECORD.encode(), b"\xef\xbb\xbf" + RECORD.encode()),
    ],
)
def test_v5_rejects_unparseable_or_rewritten_front_matter(previous: bytes, current: bytes) -> None:
    assert not source_records.only_adds_superseded_by(previous, current)


@pytest.mark.parametrize(
    ("status", "previous", "current", "message"),
    [
        ("D", RECORD.encode(), None, "V5: existing source records cannot be deleted"),
        ("M", RECORD.encode(), (RECORD + "changed\n").encode(), "V5:"),
        ("M", None, (RECORD + "new\n").encode(), None),
    ],
)
def test_immutable_change_classifies_existing_and_new_records(
    status: str, previous: bytes | None, current: bytes | None, message: str | None
) -> None:
    actual = source_records.immutable_change(status, previous, current)
    if message is None:
        assert actual is None
    else:
        assert actual is not None and actual.startswith(message)


def test_render_writes_required_fields_and_keeps_the_body() -> None:
    rendered = source_records.render(
        "Vendor guide", "2026-10-14", "Vendor documentation", "2026-10-26", "Body."
    )

    assert rendered == (
        "---\n"
        'title: "Vendor guide"\n'
        "date: 2026-10-14\n"
        'origin: "Vendor documentation"\n'
        "synced: 2026-10-26\n"
        "---\n"
        "\n"
        "Body.\n"
    )
