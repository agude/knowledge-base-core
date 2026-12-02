"""Pure publication rules and the validation they classify."""

import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from kb import curation, lint, model, publish, snapshot
from kb import git as git_module
from kb.errors import KbError

from .test_hook import git, repo

ARTICLE = "---\ntitle: Backups\nupdated: 2026-10-20\n---\n# Backups\n\n## 1. Schedule\n\nNightly.\n"


def _write(root: Path, relpath: str, text: str) -> None:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_article_changes_use_new_paths_and_ignore_deletions_and_other_files() -> None:
    changes = [
        publish.Change("A", "knowledge/new.md"),
        publish.Change("M", "knowledge/old.md"),
        publish.Change("R", "knowledge/renamed.md", "knowledge/was.md"),
        publish.Change("C", "knowledge/copy.md", "knowledge/old.md"),
        publish.Change("T", "knowledge/type.md"),
        publish.Change("D", "knowledge/gone.md"),
        publish.Change("A", "sources/tool.md"),
        publish.Change("A", "knowledge/notes.txt"),
    ]

    assert publish.changed_articles(changes) == (
        "knowledge/copy.md",
        "knowledge/new.md",
        "knowledge/old.md",
        "knowledge/renamed.md",
        "knowledge/type.md",
    )


def test_vanished_paths_are_deleted_files_and_rename_sources() -> None:
    changes = [
        publish.Change("D", "knowledge/gone.md"),
        publish.Change("R", "knowledge/new.md", "knowledge/was.md"),
        publish.Change("A", "knowledge/added.md"),
    ]

    assert publish.vanished_paths(changes) == frozenset({"knowledge/gone.md", "knowledge/was.md"})


RECORD = (
    b"---\n"
    b'title: "Existing source"\n'
    b"date: 2026-10-01\n"
    b'origin: "Test source"\n'
    b"synced: 2026-10-26\n"
    b"---\n\nOriginal body.\n"
)
NEW_RECORD = (
    b"---\n"
    b'title: "Replacement source"\n'
    b"date: 2026-10-02\n"
    b'origin: "Test source"\n'
    b"synced: 2026-10-26\n"
    b"---\n\nReplacement body.\n"
)


@pytest.mark.parametrize(
    ("case", "expected_findings"),
    [
        pytest.param("superseded-by", 0, id="only-superseded-by-added"),
        pytest.param("body", 1, id="body-changed"),
        pytest.param("front-matter", 1, id="front-matter-changed"),
        pytest.param("deleted", 1, id="record-deleted"),
        pytest.param("renamed", 1, id="record-renamed"),
        pytest.param("added", 0, id="new-record-added"),
        pytest.param("added-then-edited", 1, id="record-added-then-edited-in-range"),
        pytest.param("page", 0, id="non-record-page-changed"),
    ],
)
def test_v5_checks_a_bare_repository_commit_range(
    tmp_path: Path, case: str, expected_findings: int
) -> None:
    root = repo(
        tmp_path / "content",
        {
            "knowledge/page.md": ARTICLE.encode(),
            "sources/existing.md": RECORD,
        },
    )
    bare = tmp_path / "content.git"
    git(tmp_path, "clone", "--bare", str(root), str(bare))
    git(root, "remote", "add", "bare", str(bare))
    baseline = git(root, "rev-parse", "HEAD").strip()

    if case == "superseded-by":
        _write(root, "sources/replacement.md", NEW_RECORD.decode("utf-8"))
        _write(
            root,
            "sources/existing.md",
            RECORD.decode("utf-8").replace(
                "---\n\n", "superseded_by: sources/replacement.md\n---\n\n"
            ),
        )
    elif case == "body":
        _write(root, "sources/existing.md", RECORD.decode("utf-8").replace("Original", "Edited"))
    elif case == "front-matter":
        _write(
            root,
            "sources/existing.md",
            RECORD.decode("utf-8").replace('title: "Existing source"', 'title: "Edited source"'),
        )
    elif case == "deleted":
        (root / "sources/existing.md").unlink()
    elif case == "renamed":
        (root / "sources/existing.md").rename(root / "sources/renamed.md")
    elif case == "added":
        _write(root, "sources/new.md", NEW_RECORD.decode("utf-8"))
    elif case == "added-then-edited":
        _write(root, "sources/new.md", NEW_RECORD.decode("utf-8"))
        git(root, "add", "sources/new.md")
        git(root, "commit", "-q", "-m", "Add a valid source record")
        git(root, "push", "-q", "bare", "main")
        _write(
            root,
            "sources/new.md",
            NEW_RECORD.decode("utf-8").replace("Replacement", "Edited"),
        )
    elif case == "page":
        _write(root, "knowledge/page.md", ARTICLE + "Another page change.\n")
    else:
        pytest.fail(f"unexpected case: {case}")

    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", f"Apply {case} case")
    git(root, "push", "-q", "bare", "main")
    end_commit = git(root, "rev-parse", "HEAD").strip()

    findings = publish.record_range_findings(bare, baseline, end_commit)

    assert len(findings) == expected_findings
    if case in {"body", "front-matter", "deleted", "renamed", "added-then-edited"}:
        assert findings[
            0
        ].message == "V5: existing source records allow only adding superseded_by" or (
            case in {"deleted", "renamed"}
            and findings[0].message == "V5: existing source records cannot be deleted"
        )


def test_record_range_requires_a_full_commit_sha(tmp_path: Path) -> None:
    with pytest.raises(KbError, match="requires a full Git commit SHA"):
        publish.record_range_findings(tmp_path, "abc")


def test_record_range_checks_each_commit_including_added_then_edited_record(
    tmp_path: Path,
) -> None:
    root = repo(tmp_path / "content", {"knowledge/page.md": ARTICLE.encode()})
    bare = tmp_path / "content.git"
    git(tmp_path, "clone", "--bare", str(root), str(bare))
    git(root, "remote", "add", "bare", str(bare))
    baseline = git(root, "rev-parse", "HEAD").strip()

    _write(root, "sources/new.md", NEW_RECORD.decode("utf-8"))
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", "Add source record")
    git(root, "push", "-q", "bare", "main")
    _write(root, "sources/new.md", NEW_RECORD.decode("utf-8").replace("Replacement", "Edited"))
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", "Edit source record")
    git(root, "push", "-q", "bare", "main")
    end_commit = git(root, "rev-parse", "HEAD").strip()

    findings = publish.record_range_findings(bare, baseline, end_commit)

    assert [finding.path for finding in findings] == ["sources/new.md"]
    assert findings[0].message == "V5: existing source records allow only adding superseded_by"


def test_record_range_uses_the_selected_end_commit_and_rejects_non_ancestor(
    tmp_path: Path,
) -> None:
    root = repo(tmp_path / "content", {"knowledge/page.md": ARTICLE.encode()})
    bare = tmp_path / "content.git"
    git(tmp_path, "clone", "--bare", str(root), str(bare))
    git(root, "remote", "add", "bare", str(bare))
    baseline = git(root, "rev-parse", "HEAD").strip()

    _write(root, "sources/new.md", NEW_RECORD.decode("utf-8"))
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", "Add source record")
    selected_end = git(root, "rev-parse", "HEAD").strip()
    git(root, "push", "-q", "bare", "main")
    _write(root, "sources/new.md", NEW_RECORD.decode("utf-8").replace("Replacement", "Edited"))
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", "Edit source record")
    git(root, "push", "-q", "bare", "main")

    assert publish.record_range_findings(bare, baseline, selected_end) == []
    assert publish.record_range_findings(bare, baseline)
    with pytest.raises(KbError, match="is not an ancestor"):
        publish.record_range_findings(bare, selected_end, baseline)


@pytest.mark.parametrize(
    ("change", "validate"),
    [
        (publish.Change("D", "knowledge/a.md"), True),
        (publish.Change("R", "knowledge/b.md", "knowledge/a.md"), True),
        (publish.Change("D", "sources/tool.md"), True),
        (publish.Change("R", "sources/new.md", "sources/old.md"), True),
        (publish.Change("D", "observations/archived/20261001T120000-abcdef12.md"), True),
        (publish.Change("R", "observations/archived/n.md", "observations/archived/o.md"), True),
        (publish.Change("D", "observations/pending/20261001T120000-abcdef12.md"), True),
        (publish.Change("A", "observations/archived/20261001T120000-abcdef12.md"), False),
        (publish.Change("M", "knowledge/a.md"), True),
        (publish.Change("D", "questions/open/20261001T120000-abcdef12.md"), True),
        (publish.Change("A", "questions/open/question.md"), True),
        (publish.Change("A", "sources/tool.md"), True),
    ],
)
def test_validation_is_needed_for_published_content_or_vanished_paths(
    change: publish.Change, validate: bool
) -> None:
    assert publish.needs_validation([change]) is validate


@pytest.mark.parametrize(
    ("changes", "indexed_paths", "validate"),
    [
        pytest.param(
            [
                publish.Change("D", "observations/pending/item.md"),
                publish.Change("A", "observations/archived/item.md"),
            ],
            {"observations/archived/item.md"},
            False,
            id="staged-pending-to-archived-move",
        ),
        pytest.param(
            [publish.Change("D", "observations/pending/item.md")],
            {"observations/archived/item.md"},
            False,
            id="archived-counterpart-already-indexed",
        ),
        pytest.param(
            [publish.Change("D", "observations/pending/item.md")],
            {"observations/archived/other.md"},
            True,
            id="different-archived-counterpart",
        ),
        pytest.param(
            [publish.Change("D", "observations/pending/item.md")],
            set(),
            True,
            id="no-archived-counterpart",
        ),
    ],
)
def test_pending_observation_removal_skips_validation_only_with_indexed_archive(
    changes: list[publish.Change], indexed_paths: set[str], validate: bool
) -> None:
    assert publish.needs_validation(changes, indexed_paths) is validate


def test_classification_blocks_changed_articles_and_removed_targets_only() -> None:
    findings = [
        lint.Finding("knowledge/changed.md", 3, "error", "bad heading"),
        lint.Finding(
            "knowledge/other.md",
            4,
            "error",
            "missing local Markdown link target: gone.md",
            "knowledge/gone.md",
        ),
        lint.Finding(
            "knowledge/other.md",
            5,
            "error",
            "missing local Markdown link target: x.md",
            "knowledge/x.md",
        ),
        lint.Finding("knowledge/other.md", 6, "warning", "H2 is long"),
    ]

    verdict = publish.classify(
        findings,
        frozenset({"knowledge/changed.md"}),
        frozenset({"knowledge/gone.md"}),
    )

    assert [finding.line for finding in verdict.blocking] == [3, 4]
    assert [finding.line for finding in verdict.preexisting] == [5, 6]


@pytest.mark.parametrize(
    ("severities", "blocking_lines", "warning_lines"),
    [
        (["warning"], [], [1]),
        (["error"], [1], []),
        (["warning", "error"], [2], [1]),
    ],
)
def test_only_errors_in_changed_articles_block(
    severities: list[str], blocking_lines: list[int], warning_lines: list[int]
) -> None:
    path = "knowledge/changed.md"
    findings = [
        lint.Finding(path, line, severity, "test finding")
        for line, severity in enumerate(severities, start=1)
    ]

    verdict = publish.classify(findings, frozenset({path}), frozenset())

    assert [finding.line for finding in verdict.blocking] == blocking_lines
    assert [finding.line for finding in verdict.warnings] == warning_lines
    assert verdict.preexisting == ()


def test_validate_blocks_an_unchanged_reference_to_a_deleted_article(tmp_path: Path) -> None:
    _write(tmp_path, "knowledge/index.md", ARTICLE.replace("Backups", "Index") + "\n[b](b.md)\n")
    _write(tmp_path, "knowledge/b.md", ARTICLE)
    (tmp_path / "knowledge/b.md").unlink()

    verdict = publish.validate(tmp_path, [publish.Change("D", "knowledge/b.md")])

    assert [finding.path for finding in verdict.blocking] == ["knowledge/index.md"]
    assert verdict.blocking[0].target == "knowledge/b.md"
    assert verdict.preexisting == ()


@pytest.mark.parametrize(
    ("reference", "blocked"),
    [
        pytest.param("See [question](../questions/open/question.md).", True, id="paragraph"),
        pytest.param(
            "- Outer\n  - [question](../questions/open/question.md)",
            True,
            id="nested-list",
        ),
        pytest.param(
            "| Question |\n| --- |\n| [question](../questions/open/question.md) |",
            True,
            id="table",
        ),
        pytest.param("```md\n[example](../questions/open/question.md)\n```", False, id="code"),
        pytest.param(
            "Dr. Smith cited [question](../questions/open/question.md), e.g. in notes.\r\n",
            True,
            id="abbreviation-and-crlf",
        ),
    ],
)
def test_vanished_reference_scan_parses_only_git_grep_candidates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reference: str,
    blocked: bool,
) -> None:
    question = "questions/open/question.md"
    root = repo(
        tmp_path / "content",
        {
            "knowledge/referrer.md": ((ARTICLE + "\n" + reference + "\n").encode()),
            "knowledge/unrelated.md": ARTICLE.replace("Backups", "Unrelated").encode(),
            question: b"Question.\n",
        },
    )
    (root / question).unlink()
    git(root, "add", "--all")
    index = snapshot.read_index(root, lazy=True)
    baseline = snapshot.read_head(root, "hook", lazy=True)
    parsed: list[str] = []
    blob_reads: list[str] = []
    real_parse = model.parse
    real_run_bytes = git_module.run_bytes

    def parse(path: str, text: str) -> model.Document:
        parsed.append(path)
        return real_parse(path, text)

    def run_bytes(
        root_arg: Path, *words: str, **keywords: Any
    ) -> subprocess.CompletedProcess[bytes]:
        if words[:2] == ("cat-file", "blob"):
            blob_reads.append(words[2])
        return real_run_bytes(root_arg, *words, **keywords)

    monkeypatch.setattr(model, "parse", parse)
    monkeypatch.setattr(git_module, "run_bytes", run_bytes)
    verdict = publish.validate(
        root, [publish.Change("D", question)], content=index, baseline=baseline
    )

    assert bool(verdict.blocking) is blocked
    assert [finding.target for finding in verdict.blocking] == ([question] if blocked else [])
    assert "knowledge/referrer.md" in parsed
    assert "knowledge/unrelated.md" not in parsed
    unrelated_blob = git(root, "rev-parse", "HEAD:knowledge/unrelated.md").strip()
    assert unrelated_blob not in blob_reads


def test_vanished_reference_scan_finds_links_through_symlink_aliases(
    tmp_path: Path,
) -> None:
    target = "sources/target.md"
    root = repo(
        tmp_path / "content",
        {
            "knowledge/referrer.md": (ARTICLE + "\nSee [source](../sources/alias.md).\n").encode(),
            target: b"Source record.\n",
        },
    )
    (root / "sources/alias.md").symlink_to("target.md")
    git(root, "add", "--", "sources/alias.md")
    git(root, "commit", "-qm", "Add source alias")
    (root / target).unlink()
    git(root, "add", "--all")
    index = snapshot.read_index(root, lazy=True)
    baseline = snapshot.read_head(root, "hook", lazy=True)

    verdict = publish.validate(
        root, [publish.Change("D", target)], content=index, baseline=baseline
    )

    assert any(
        finding.path == "knowledge/referrer.md" and finding.target == target
        for finding in verdict.blocking
    )


def test_validate_warns_about_legacy_sources_in_changed_articles(tmp_path: Path) -> None:
    text = ARTICLE.replace("\n---\n", "\nsources:\n  - sources/gone.txt\n---\n", 1)
    _write(tmp_path, "knowledge/a.md", text)

    verdict = publish.validate(tmp_path, [publish.Change("M", "knowledge/a.md")])

    assert verdict.blocking == ()
    assert [finding.message for finding in verdict.warnings] == [
        "deprecated: front matter sources",
        "V3: orphan page has no inbound links from other knowledge pages",
    ]


def test_validate_refuses_a_changed_article_that_is_not_utf8(tmp_path: Path) -> None:
    (tmp_path / "knowledge").mkdir()
    (tmp_path / "knowledge/bad.md").write_bytes(b"\xff\xfe# Bad\n")

    verdict = publish.validate(tmp_path, [publish.Change("A", "knowledge/bad.md")])

    assert "article is not valid UTF-8" in [finding.message for finding in verdict.blocking]


@pytest.mark.parametrize(
    ("change", "current_files", "message"),
    [
        pytest.param(
            publish.Change("M", "sources/record.md"),
            lambda previous: {
                "sources/record.md": ("100644", (previous + "Changed body.\n").encode())
            },
            "V5: existing source records allow only adding superseded_by",
            id="body-edit",
        ),
        pytest.param(
            publish.Change("M", "sources/record.md"),
            lambda previous: {
                "sources/record.md": (
                    "100644",
                    model.edit_front_matter(previous, "superseded_by", "sources/new.md").encode(),
                ),
                "sources/new.md": ("100644", previous.encode()),
            },
            None,
            id="superseded-by-only",
        ),
        pytest.param(
            publish.Change("D", "sources/record.md"),
            lambda _previous: {},
            "V5: existing source records cannot be deleted",
            id="delete",
        ),
        pytest.param(
            publish.Change("R", "sources/new.md", "sources/record.md"),
            lambda previous: {"sources/new.md": ("100644", previous.encode())},
            "V5: existing source records cannot be deleted",
            id="rename",
        ),
        pytest.param(
            publish.Change("A", "sources/new.md"),
            lambda previous: {"sources/new.md": ("100644", previous.encode())},
            None,
            id="add",
        ),
        pytest.param(
            publish.Change("A", "sources/new.md"),
            lambda previous: {
                "sources/new.md": (
                    "100644",
                    model.edit_front_matter(
                        model.edit_front_matter(previous, "supersedes", "sources/other.md"),
                        "superseded_by",
                        "sources/other.md",
                    ).encode(),
                ),
                "sources/other.md": ("100644", previous.encode()),
            },
            "V5: supersedes and superseded_by must not name the same record",
            id="mutual-supersede-cycle",
        ),
        pytest.param(
            publish.Change("A", "sources/new.md"),
            lambda previous: {
                "sources/new.md": (
                    "100644",
                    model.edit_front_matter(
                        model.edit_front_matter(previous, "supersedes", "sources/other.md"),
                        "superseded_by",
                        "sources/replacement.md",
                    ).encode(),
                ),
                "sources/other.md": ("100644", previous.encode()),
                "sources/replacement.md": ("100644", previous.encode()),
            },
            None,
            id="different-supersede-targets",
        ),
    ],
)
def test_validate_enforces_v5_for_source_only_publications(
    tmp_path: Path,
    change: publish.Change,
    current_files: Callable[[str], dict[str, tuple[str, bytes]]],
    message: str | None,
) -> None:
    previous_text = (
        "---\ntitle: Record\ndate: 2026-10-01\norigin: Notes\nsynced: 2026-10-01\n"
        "---\n\nOriginal body.\n"
    )
    previous = previous_text.encode()
    baseline = snapshot.GitFiles(tmp_path, {"sources/record.md": ("100644", previous)})
    current = snapshot.GitFiles(tmp_path, current_files(previous_text))

    verdict = publish.validate(tmp_path, [change], content=current, baseline=baseline)

    assert [finding.message for finding in verdict.blocking] == (
        [] if message is None else [message]
    )


def test_validate_refuses_a_source_type_change(tmp_path: Path) -> None:
    relpath = "sources/record.md"
    baseline = snapshot.GitFiles(tmp_path, {relpath: ("120000", b"record-target.md")})
    current = snapshot.GitFiles(
        tmp_path,
        {relpath: ("100644", b"---\ntitle: Record\n---\n\nBody.\n")},
    )

    verdict = publish.validate(
        tmp_path,
        [publish.Change("T", relpath)],
        content=current,
        baseline=baseline,
    )

    assert [finding.message for finding in verdict.blocking] == [
        "V5: existing source records allow only adding superseded_by"
    ]


@pytest.mark.parametrize(
    ("current_mode", "blocked"),
    [
        pytest.param("120000", True, id="symlink"),
        pytest.param("160000", True, id="gitlink"),
        pytest.param("100644", False, id="regular-file"),
        pytest.param("100755", False, id="executable-regular-file"),
    ],
)
def test_validate_checks_non_markdown_source_type_changes_are_regular_files(
    tmp_path: Path, current_mode: str, blocked: bool
) -> None:
    baseline = snapshot.GitFiles(tmp_path, {"sources/.gitkeep": ("100644", b"")})
    current = snapshot.GitFiles(tmp_path, {"sources/.gitkeep": (current_mode, b"../other")})

    verdict = publish.validate(
        tmp_path,
        [publish.Change("T", "sources/.gitkeep")],
        content=current,
        baseline=baseline,
    )

    assert [finding.message for finding in verdict.blocking] == (
        ["V5: source entries must be regular files"] if blocked else []
    )


@pytest.mark.parametrize(
    ("change", "current_files", "message"),
    [
        pytest.param(
            publish.Change("M", "sources/linked.md"),
            {"sources/linked.md": ("120000", b"other-target.md")},
            "V5: existing source records allow only adding superseded_by",
            id="edit-symlink",
        ),
        pytest.param(
            publish.Change("D", "sources/linked.md"),
            {},
            "V5: existing source records cannot be deleted",
            id="delete-symlink",
        ),
    ],
)
def test_validate_refuses_changes_to_existing_nonregular_sources(
    tmp_path: Path,
    change: publish.Change,
    current_files: dict[str, tuple[str, bytes]],
    message: str,
) -> None:
    relpath = "sources/linked.md"
    baseline = snapshot.GitFiles(tmp_path, {relpath: ("120000", b"record-target.md")})
    current = snapshot.GitFiles(tmp_path, current_files)

    verdict = publish.validate(tmp_path, [change], content=current, baseline=baseline)

    assert [finding.message for finding in verdict.blocking] == [message]


def test_the_commit_message_lists_every_outcome_and_change_once(tmp_path: Path) -> None:
    complete = curation.begin_archive(
        curation.Member("one.md", "a" * 64, 3),
        "incorporated",
        [
            curation.Destination("knowledge/a.md#2", "Second"),
            curation.Destination("knowledge/b.md", None),
        ],
        None,
        "b" * 64,
    )
    duplicate = curation.begin_archive(
        curation.Member("two.md", "c" * 64, 3),
        "duplicate",
        [curation.Destination("knowledge/a.md#1", "First")],
        None,
        "d" * 64,
    )
    ephemeral = curation.begin_archive(
        curation.Member("three.md", "e" * 64, 3), "ephemeral", [], "Session-only", "f" * 64
    )
    batch = curation.make_batch(
        "20261026T120000-a1b2c3d4",
        datetime(2026, 10, 26, 12, tzinfo=UTC),
        100,
        [
            curation.finish_archive(complete),
            curation.finish_archive(duplicate),
            curation.finish_archive(ephemeral),
            curation.defer_member(curation.Member("four.md", "1" * 64, 3), "Need owner"),
            curation.drop_member(curation.Member("five.md", "2" * 64, 3), "Input removed"),
        ],
    )
    changes = [
        publish.Change("M", "knowledge/a.md"),
        publish.Change("A", "knowledge/new.md"),
        publish.Change("D", "knowledge/old.md"),
        publish.Change("A", "sources/tool.md"),
        publish.Change("A", "questions/resolved/q.md"),
        publish.Change("D", "questions/open/q.md"),
    ]

    _write(tmp_path, "knowledge/a.md", "# Title\n## First\n## Second\n")
    message = publish.render_message(batch.id, batch, changes, snapshot.Worktree(tmp_path))

    assert message == (
        "Curate 20261026T120000-a1b2c3d4: 1 incorporated, 1 duplicate, 1 ephemeral, "
        "1 deferred, 1 dropped\n"
        "\n"
        "Articles changed:\n"
        "- knowledge/a.md (modified)\n"
        "- knowledge/new.md (added)\n"
        "- knowledge/old.md (deleted)\n"
        "\n"
        "Source records changed:\n"
        "- sources/tool.md (added)\n"
        "\n"
        "Outcomes:\n"
        "- one.md: incorporated -> knowledge/a.md#second, knowledge/b.md\n"
        "- two.md: duplicate -> knowledge/a.md#first\n"
        "- three.md: ephemeral (Session-only)\n"
        "- four.md: deferred (Need owner)\n"
        "- five.md: dropped (Input removed)\n"
        "\n"
        "Questions resolved:\n"
        "- questions/resolved/q.md\n"
    )


def test_name_status_output_parses_renames_copies_and_plain_changes() -> None:
    output = "M\0knowledge/a.md\0R087\0knowledge/was.md\0knowledge/now.md\0C100\0a\0b\0D\0x\0"

    assert publish.parse_name_status(output) == [
        publish.Change("M", "knowledge/a.md"),
        publish.Change("R", "knowledge/now.md", "knowledge/was.md"),
        publish.Change("C", "b", "a"),
        publish.Change("D", "x"),
    ]
    assert publish.parse_name_status("") == []
    assert publish.parse_name_status("M\0a") == [publish.Change("M", "a")]


def test_the_message_names_renamed_articles_and_questions_resolved_by_a_move(
    tmp_path: Path,
) -> None:
    member = curation.begin_archive(
        curation.Member("one.md", "a" * 64, 3),
        "incorporated",
        [curation.Destination("knowledge/now.md#1", "First")],
        None,
        "b" * 64,
    )
    batch = curation.make_batch(
        "20261026T120000-a1b2c3d4",
        datetime(2026, 10, 26, 12, tzinfo=UTC),
        100,
        [curation.finish_archive(member)],
    )
    changes = [
        publish.Change("R", "knowledge/now.md", "knowledge/was.md"),
        publish.Change("R", "questions/resolved/q.md", "questions/open/q.md"),
    ]

    _write(tmp_path, "knowledge/now.md", "# Title\n## First\n")
    message = publish.render_message(batch.id, batch, changes, snapshot.Worktree(tmp_path))

    assert "- knowledge/now.md (renamed from knowledge/was.md)\n" in message
    assert "Questions resolved:\n- questions/resolved/q.md\n" in message


@pytest.mark.parametrize(
    ("prose", "blocked"),
    [
        ("[Removed](../sources/old.txt)", True),
        ("- Outer\n  - [Removed](../sources/old.txt)", True),
        ("| Source |\n| --- |\n| [Removed](../sources/old.txt) |", True),
        ("Dr. Smith cited [Removed](../sources/old.txt), e.g. in notes.\r\n", True),
        ("\x60\x60\x60md\n[Example](../sources/old.txt)\n\x60\x60\x60", False),
        ("[Already missing](../sources/absent.txt)", False),
    ],
)
def test_source_only_publication_checks_vanished_references_without_full_lint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prose: str, blocked: bool
) -> None:
    path = "sources/old.txt"
    article = {"knowledge/a.md": ("100644", (ARTICLE + "\n" + prose + "\n").encode())}
    baseline = snapshot.GitFiles(tmp_path, {**article, path: ("100644", b"evidence")})
    index = snapshot.GitFiles(tmp_path, article)

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("source-only change ran full validation")

    monkeypatch.setattr(lint, "check_document", unexpected)
    monkeypatch.setattr(lint, "orphan_findings", unexpected)
    monkeypatch.setattr(publish, "LinkIndex", unexpected)

    verdict = publish.validate(
        tmp_path, [publish.Change("D", path)], content=index, baseline=baseline
    )

    assert bool(verdict.blocking) is blocked
    assert verdict.warnings == verdict.preexisting == ()
    if blocked:
        assert verdict.blocking[0].target == path


@pytest.mark.parametrize(("fragment", "blocked"), [("valid", True), ("preexisting", False)])
def test_source_only_publication_compares_references_to_a_removed_alias(
    tmp_path: Path, fragment: str, blocked: bool
) -> None:
    alias = "sources/alias.md"
    files = {
        "knowledge/a.md": ("100644", (ARTICLE + f"\n[Alias](../{alias}#{fragment})\n").encode()),
        "sources/target.md": ("100644", b"## Valid\n"),
    }
    index = snapshot.GitFiles(tmp_path, files)
    baseline = snapshot.GitFiles(tmp_path, {**files, alias: ("120000", b"target.md")})

    verdict = publish.validate(
        tmp_path, [publish.Change("D", alias)], content=index, baseline=baseline
    )

    references = [finding for finding in verdict.blocking if finding.reference is not None]
    assert bool(references) is blocked
