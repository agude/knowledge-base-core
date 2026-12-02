"""Tests for local links considered by the curation rebase guard."""

from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from kb import curate_conflicts, git, model, publish
from kb.errors import KbError


@pytest.mark.parametrize(
    ("name", "body", "expected"),
    [
        (
            "nested list link",
            "- Parent\n  - [target](target.md)\n",
            {"knowledge/target.md"},
        ),
        (
            "table link",
            "| Page | Link |\n| --- | --- |\n| target | [open](target.md) |\n",
            {"knowledge/target.md"},
        ),
        (
            "fenced code is ignored",
            "```markdown\n[not a link](target.md)\n```\n",
            set(),
        ),
        (
            "inline code is ignored",
            "Use `[not a link](target.md)` as an example.\n",
            set(),
        ),
        (
            "CRLF link",
            "[target](target.md)\r\n",
            {"knowledge/target.md"},
        ),
        (
            "abbreviated link label with fragment and query",
            "[NAS][nas]\n\n[nas]: target.md?view=short#status\n",
            {"knowledge/target.md"},
        ),
        (
            "external link is ignored",
            "[target](https://example.invalid/target.md)\n",
            set(),
        ),
        (
            "normalized parent path",
            "[target](./nested/../target.md)\n",
            {"knowledge/target.md"},
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_linked_targets_uses_markdown_links(name: str, body: str, expected: set[str]) -> None:
    document = model.parse("knowledge/workflow.md", body)

    assert curate_conflicts.linked_targets(document) == expected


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


@pytest.mark.parametrize(
    ("name", "batch", "upstream", "batch_text", "upstream_text", "expected_source"),
    [
        (
            "upstream deletes a linked page",
            (publish.Change("M", "knowledge/workflow.md"),),
            (publish.Change("D", "knowledge/infra/nas.md"),),
            "[NAS](infra/nas.md)\n",
            "",
            "knowledge/workflow.md",
        ),
        (
            "upstream renames a linked page",
            (publish.Change("M", "knowledge/workflow.md"),),
            (publish.Change("R", "knowledge/infra/new.md", "knowledge/infra/nas.md"),),
            "[NAS](infra/nas.md)\n",
            "",
            "knowledge/workflow.md",
        ),
        (
            "upstream adds a link to a batch deletion",
            (publish.Change("D", "knowledge/infra/nas.md"),),
            (publish.Change("M", "knowledge/workflow.md"),),
            "",
            "[NAS](infra/nas.md)\n",
            "knowledge/workflow.md",
        ),
        (
            "upstream adds a link to a batch rename",
            (publish.Change("R", "knowledge/infra/new.md", "knowledge/infra/nas.md"),),
            (publish.Change("M", "knowledge/workflow.md"),),
            "",
            "[NAS](infra/nas.md)\n",
            "knowledge/workflow.md",
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_link_removals_overlap_in_both_directions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    batch: tuple[publish.Change, ...],
    upstream: tuple[publish.Change, ...],
    batch_text: str,
    upstream_text: str,
    expected_source: str,
) -> None:
    reads = {
        ("knowledge/workflow.md", None): batch_text,
        ("knowledge/workflow.md", "a" * 40): upstream_text,
    }
    monkeypatch.setattr(
        curate_conflicts,
        "_article_text",
        lambda _root, path, revision: reads[(path, revision)],
    )
    conflicts: dict[str, curate_conflicts.Conflict] = defaultdict(curate_conflicts.Conflict)

    curate_conflicts._add_link_conflicts(
        tmp_path,
        conflicts,
        batch,
        upstream,
        batch_revision=None,
        remote_revision="a" * 40,
    )

    assert "knowledge/infra/nas.md" in conflicts, name
    conflict = conflicts["knowledge/infra/nas.md"]
    assert conflict.remote
    assert expected_source in conflict.sources
    if "batch" in name:
        assert conflict.remote_paths == {"knowledge/workflow.md"}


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


@pytest.mark.parametrize(
    ("origin", "tracking", "log_output", "base_ref", "exclude", "expected"),
    [
        (False, False, "", False, None, None),
        (True, False, "a" * 40, False, None, None),
        (True, False, "a" * 40, True, None, "20261028T120000-a1b2c3d4"),
        (True, True, "", False, None, None),
        (
            True,
            True,
            "a" * 40 + "\n",
            False,
            None,
            "20261028T120000-a1b2c3d4",
        ),
        (True, True, "a" * 40 + "\n", False, "20261028T120000-a1b2c3d4", None),
    ],
    ids=[
        "without-origin",
        "without-tracking-or-base-ref",
        "base-ref-without-tracking-ref",
        "no-unpublished-batch",
        "find-batch",
        "exclude-batch",
    ],
)
def test_unpublished_batch_uses_tracking_or_base_ref(
    monkeypatch: pytest.MonkeyPatch,
    origin: bool,
    tracking: bool,
    log_output: str,
    base_ref: bool,
    exclude: str | None,
    expected: str | None,
) -> None:
    run_id = "20261028T120000-a1b2c3d4"

    def fake_run(_root: Path, *words: str, **_kwargs: object) -> SimpleNamespace:
        if words == ("remote", "get-url", "origin"):
            return SimpleNamespace(returncode=0 if origin else 2, stdout="", stderr="")
        if words == ("show-ref", "--verify", "--quiet", "refs/remotes/origin/main"):
            return SimpleNamespace(returncode=0 if tracking else 1, stdout="", stderr="")
        if words == ("rev-parse", "--show-prefix"):
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if words[:1] == ("log",):
            return SimpleNamespace(returncode=0, stdout=log_output, stderr="")
        if words == (
            "rev-parse",
            "--verify",
            "--quiet",
            f"refs/kb/curate/{run_id}/base^{{commit}}",
        ):
            return SimpleNamespace(returncode=0 if base_ref else 1, stdout="b" * 40, stderr="")
        if words[:1] == ("diff-tree",):
            return SimpleNamespace(
                returncode=0,
                stdout=f"observations/batches/{run_id}.json\n",
                stderr="",
            )
        pytest.fail(f"unexpected git command: {words}")

    monkeypatch.setattr(git, "run", fake_run)

    actual = curate_conflicts.unpublished_batch(
        Path("unused"), "main", who="curate", exclude=exclude
    )

    assert actual == expected
