"""Source record rendering and the exact edit allowed by V5."""

from collections.abc import Callable
from pathlib import Path

import pytest

from kb import model, publish, snapshot, source_records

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


@pytest.mark.parametrize(
    ("line", "mode", "has_target", "accepted"),
    [
        pytest.param("sources/new.md", "100644", True, True, id="first-field"),
        pytest.param("sources/new.md", "100755", True, True, id="executable-target"),
        pytest.param("sources/new.md", "120000", True, False, id="symlink-target"),
        pytest.param("sources/new.md", "100644", False, False, id="missing"),
        pytest.param("sources/old.md", "100644", True, False, id="self"),
        pytest.param("https://example.com/sources/new.md", "100644", True, False, id="url"),
        pytest.param("sources/new.md # comment.md", "100644", True, False, id="comment"),
        pytest.param("sources/new.md\rghost.md", "100644", True, False, id="bare-cr"),
        pytest.param('"sources/new.md"', "100644", True, False, id="double-quoted"),
        pytest.param("'sources/new.md'", "100644", True, False, id="single-quoted"),
        pytest.param('sources/"new".md', "100644", True, False, id="embedded-quotes"),
        pytest.param("", "100644", True, False, id="empty"),
        pytest.param("  ", "100644", True, False, id="spaces"),
        pytest.param("sources/../sources/new.md", "100644", True, False, id="dot-segment"),
        pytest.param("sources/new.md#top", "100644", True, False, id="fragment"),
        pytest.param("sources/new.txt", "100644", True, False, id="not-markdown"),
    ],
)
def test_v5_checks_the_literal_replacement_in_the_index(
    tmp_path: Path, line: str, mode: str, has_target: bool, accepted: bool
) -> None:
    path = "sources/old.md"
    baseline = snapshot.GitFiles(tmp_path, {path: ("100644", RECORD.encode())})
    edited = RECORD.replace("---\n", f"---\nsuperseded_by: {line}\n", 1)
    files = {path: ("100644", edited.encode())}
    if has_target:
        files["sources/new.md"] = (mode, RECORD.encode())
    index = snapshot.GitFiles(tmp_path, files)

    findings = publish.v5_findings([publish.Change("M", path)], index, baseline)

    assert bool(findings) is not accepted


@pytest.mark.parametrize(
    ("status", "path", "old_path", "mode", "blocked"),
    [
        ("A", "sources/new.md", None, "120000", True),
        ("R", "sources/new.md", "misc/alias", "120000", True),
        ("C", "sources/new.md", "misc/alias", "120000", True),
        ("A", "sources/new.md", None, "160000", True),
        ("A", "sources/new.md", None, "100644", False),
        ("R", "sources/new.md", "misc/regular", "100755", False),
        ("A", "sources/.gitkeep", None, "100644", False),
        ("A", "sources/.gitkeep", None, "120000", True),
        ("D", "sources/.gitkeep", None, "100644", False),
        ("R", "misc/keep", "sources/.gitkeep", "100644", False),
        ("M", "sources/.gitkeep", None, "100644", False),
        ("M", "sources/old.md", None, "100755", True),
        ("M", "sources/old.md", None, "100644", False),
    ],
)
def test_v5_selects_record_changes_and_checks_source_modes(
    tmp_path: Path, status: str, path: str, old_path: str | None, mode: str, blocked: bool
) -> None:
    original = RECORD.encode()
    baseline = snapshot.GitFiles(
        tmp_path, {"sources/old.md": ("100644", original), "sources/.gitkeep": ("100644", b"")}
    )
    text = (
        model.edit_front_matter(RECORD, "superseded_by", "sources/next.md")
        if status == "M"
        else RECORD
    )
    files = {"sources/next.md": ("100644", original)}
    if status != "D":
        files[path] = (mode, text.encode())
    findings = publish.v5_findings(
        [publish.Change(status, path, old_path)], snapshot.GitFiles(tmp_path, files), baseline
    )

    assert bool(findings) is blocked


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (RECORD, None),
        (RECORD.replace("\n", "\r\n"), None),
        (RECORD + "Body.\n\n- Outer\n  - Nested.\n", None),
        (RECORD.replace('title: "Research note"\n', ""), "requires title"),
        (RECORD.replace("date: 2026-10-01\n", ""), "requires date"),
        (RECORD.replace('origin: "Vendor documentation"\n', ""), "requires origin"),
        (RECORD.replace("synced: 2026-10-26\n", ""), "requires synced"),
        (RECORD.replace("date: 2026-10-01", "date: yesterday"), "date must be"),
        (RECORD.replace("synced: 2026-10-26", "synced: 2026-02-30"), "synced must be"),
        (
            RECORD.replace("date: 2026-10-01", "date: 2026-10-01\ndate: 2026-10-02"),
            "duplicate date",
        ),
        (RECORD.replace('origin: "Vendor documentation"', 'origin: ""'), "requires origin"),
        (RECORD.replace("---\n", "", 1), "requires closed front matter"),
        (RECORD.removesuffix("---\n\n"), "requires closed front matter"),
        (RECORD.replace("---\n\n", "supersedes: sources/old.md\n---\n\n"), None),
        (RECORD.replace("---\n\n", "supersedes: sources/missing.md\n---\n\n"), "supersedes"),
        (RECORD.replace("---\n\n", "supersedes: sources/new.md\n---\n\n"), "supersedes"),
        (RECORD.replace("---\n\n", 'supersedes: "sources/old.md"\n---\n\n'), "supersedes"),
        (RECORD.replace("---\n\n", "supersedes:\n  - sources/old.md\n---\n\n"), "supersedes"),
    ],
)
def test_added_records_require_metadata_and_resolving_backlinks(
    tmp_path: Path, text: str, problem: str | None
) -> None:
    path = "sources/new.md"
    index = snapshot.GitFiles(
        tmp_path, {path: ("100644", text.encode()), "sources/old.md": ("100644", RECORD.encode())}
    )

    findings = publish.v5_findings([publish.Change("A", path)], index, None)

    if problem is None:
        assert findings == []
    else:
        assert len(findings) == 1
        assert problem in findings[0].message


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("  Café -- guide  ", "café-guide"),
        ("Cafe\u0301 — notes", "café-notes"),
        ("U.S.   NAS---notes?!", "us-nas-notes"),
        ("...?!", "record"),
        ("a" * 100, "a" * 100),
        ("a" * 100 + "-b", "a" * 100),
        ("word-" * 30, "-".join(["word"] * 20)),
        ("界" * 75, "界" * 33),
        ("a" * 99 + "界", "a" * 99),
    ],
)
def test_slug_normalizes_and_caps_at_utf8_boundaries(title: str, expected: str) -> None:
    assert source_records.slug(title) == expected


@pytest.mark.parametrize("relative", ["README.md", "src/kb/data/skills/curate/SKILL.md"])
def test_documentation_explains_how_to_correct_an_unpushed_record(relative: str) -> None:
    repository = Path(__file__).resolve().parents[2]
    text = (repository / relative).read_text(encoding="utf-8")

    assert "`git reset --soft HEAD~1`" in text
    assert "never been pushed" in text
    assert "`git commit -C ORIG_HEAD`" in text
    assert "`git commit --amend`" not in text
