"""Tests for the curation page overlap guard."""

from pathlib import Path

import pytest

from kb import curate_conflicts, publish
from kb.errors import KbError


@pytest.mark.parametrize(
    ("name", "batch", "other", "expected"),
    [
        (
            "same page",
            (publish.Change("M", "knowledge/a.md"),),
            (publish.Change("M", "knowledge/a.md"),),
            {"knowledge/a.md"},
        ),
        (
            "batch renames page",
            (publish.Change("R", "knowledge/new.md", "knowledge/old.md"),),
            (publish.Change("M", "knowledge/old.md"),),
            {"knowledge/old.md", "knowledge/new.md"},
        ),
        (
            "batch add and delete pair when the deleted path overlaps",
            (
                publish.Change("A", "knowledge/new.md"),
                publish.Change("D", "knowledge/old.md"),
            ),
            (publish.Change("M", "knowledge/old.md"),),
            {"knowledge/old.md", "knowledge/new.md"},
        ),
        (
            "other side renames page",
            (publish.Change("M", "knowledge/old.md"),),
            (publish.Change("R", "knowledge/new.md", "knowledge/old.md"),),
            {"knowledge/old.md", "knowledge/new.md"},
        ),
        (
            "upstream add and delete pair when the deleted path overlaps",
            (publish.Change("M", "knowledge/old.md"),),
            (
                publish.Change("A", "knowledge/new.md"),
                publish.Change("D", "knowledge/old.md"),
            ),
            {"knowledge/old.md", "knowledge/new.md"},
        ),
        (
            "unrelated addition and deletion are not paired",
            (publish.Change("M", "knowledge/new.md"),),
            (
                publish.Change("A", "knowledge/new.md"),
                publish.Change("D", "knowledge/old.md"),
            ),
            {"knowledge/new.md"},
        ),
        (
            "delete overlaps edit",
            (publish.Change("D", "knowledge/a.md"),),
            (publish.Change("M", "knowledge/a.md"),),
            {"knowledge/a.md"},
        ),
        (
            "both add same page",
            (publish.Change("A", "knowledge/a.md"),),
            (publish.Change("A", "knowledge/a.md"),),
            {"knowledge/a.md"},
        ),
        (
            "untouched pages",
            (publish.Change("M", "knowledge/a.md"),),
            (publish.Change("M", "knowledge/b.md"),),
            set(),
        ),
        (
            "non-knowledge paths",
            (publish.Change("M", "sources/a.md"),),
            (publish.Change("M", "sources/a.md"),),
            set(),
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_direct_overlaps_covers_renames_deletes_and_additions(
    name: str,
    batch: tuple[publish.Change, ...],
    other: tuple[publish.Change, ...],
    expected: set[str],
) -> None:
    assert curate_conflicts.direct_overlaps(batch, other) == expected


def test_empty_batch_pages_return_before_git_diffs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        curate_conflicts,
        "_changes",
        lambda *_args: pytest.fail("empty batch must not compute page diffs"),
    )

    curate_conflicts.refuse_overlaps(Path("unused"), None, (), run_id="20261028T120000-a1b2c3d4")


def test_local_overlap_recovery_command_names_the_current_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = "b" * 40
    head = "a" * 40
    monkeypatch.setattr(curate_conflicts, "_require_commit", lambda *_args: None)
    monkeypatch.setattr(curate_conflicts, "git_output", lambda *_args, **_kwargs: head)
    monkeypatch.setattr(curate_conflicts, "is_ancestor", lambda *_args: False)

    with pytest.raises(KbError) as raised:
        curate_conflicts.refuse_overlaps(
            Path("unused"),
            base,
            (publish.Change("M", "knowledge/page.md"),),
            run_id="20261028T120000-a1b2c3d4",
        )

    assert f"kb curate rebase 20261028T120000-a1b2c3d4 {head}" in str(raised.value)
