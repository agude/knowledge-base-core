"""End-to-end tests for curation destinations and their publication."""

import json
import re
import shlex
import sys
from pathlib import Path

import pytest

from .harness import Kb, run_git

RUN_RE = re.compile(r"Created batch: ([0-9]{8}T[0-9]{6}-[0-9a-f]{8})\n")
ARTICLE = (
    "---\ntitle: Workflow\nupdated: 2026-10-20\n"
    "sources:\n  - observations/archived/older.md\n---\n\n# Workflow\n\n"
    "## First\n\nFirst fact.\n\n## Second\n\n"
    "<!-- kb-section: sources=observations/archived/older.md -->\n\n"
    "Second fact.\n"
)
# The article after the batch writes its fact.
BATCH_ARTICLE = ARTICLE + "\nWritten in the batch.\n"


def _batch(kb: Kb, *names: str) -> str:
    pending = kb.content / "observations" / "pending"
    for name in names:
        (pending / name).write_text(
            f"---\ntitle: {name}\ncreated: 2026-10-24\n---\n\nEvidence for {name}.\n",
            encoding="utf-8",
        )
    (kb.content / "observations" / "archived").mkdir(parents=True, exist_ok=True)
    (kb.content / "observations" / "archived" / "older.md").write_text(
        "---\ntitle: older\ncreated: 2026-09-01\n---\n\nOlder evidence.\n", encoding="utf-8"
    )
    _article(kb).write_text(ARTICLE, encoding="utf-8")
    run_git(kb.content, "add", "--all")
    run_git(kb.content, "commit", "-q", "-m", "Prepare the curation fixture")
    started = kb("curate", "start", "--no-sync", "--max-bytes", "100000", *names)
    assert started.returncode == 0, started.stderr
    match = RUN_RE.search(started.stdout)
    assert match is not None, started.stdout
    # An incorporated outcome needs an article that the batch changed.
    _article(kb).write_text(BATCH_ARTICLE, encoding="utf-8")
    return match.group(1)


def _article(kb: Kb) -> Path:
    return kb.content / "knowledge" / "workflow.md"


def _destinations(kb: Kb, run: str, filename: str) -> list[dict[str, str]]:
    manifest = kb.content / "observations" / "batches" / f"{run}.json"
    batch = json.loads(manifest.read_text(encoding="utf-8"))
    member = next(item for item in batch["members"] if item["filename"] == filename)
    return list(member["destinations"])


def test_complete_and_finish_preserve_legacy_sources_and_record_heading_slugs(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md", "section.md")

    front = git_kb(
        "curate",
        "complete",
        run,
        "front.md",
        "--disposition",
        "incorporated",
        "knowledge/workflow.md#1",
    )
    section = git_kb(
        "curate",
        "complete",
        run,
        "section.md",
        "--disposition",
        "duplicate",
        "knowledge/workflow.md#2",
    )

    assert front.returncode == 0, front.stderr
    assert section.returncode == 0, section.stderr
    assert _article(git_kb).read_text(encoding="utf-8") == BATCH_ARTICLE

    finished = git_kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    assert run_git(git_kb.content, "show", "HEAD:knowledge/workflow.md") == BATCH_ARTICLE
    message = run_git(git_kb.content, "log", "-1", "--format=%B")
    assert "front.md: incorporated -> knowledge/workflow.md#first\n" in message
    assert "section.md: duplicate -> knowledge/workflow.md#second\n" in message


def test_finish_renumbers_a_destination_whose_heading_moved(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md")
    completed = git_kb(
        "curate",
        "complete",
        run,
        "front.md",
        "--disposition",
        "incorporated",
        "knowledge/workflow.md#2",
    )
    assert completed.returncode == 0, completed.stderr
    inserted = git_kb(
        "edit", "insert", "knowledge/workflow.md", "--after", "top", stdin="## Zeroth\n\nText."
    )
    assert inserted.returncode == 0, inserted.stderr

    finished = git_kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    assert (
        "Renumbered destination: front.md: knowledge/workflow.md#2 -> "
        "knowledge/workflow.md#3 | Second\n"
    ) in finished.stdout
    assert _destinations(git_kb, run, "front.md") == [
        {"locator": "knowledge/workflow.md#3", "heading": "Second"}
    ]
    message = run_git(git_kb.content, "log", "-1", "--format=%B")
    assert "front.md: incorporated -> knowledge/workflow.md#second\n" in message


def test_finish_uses_unicode_and_unique_document_order_anchors(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md")
    _article(git_kb).write_text(
        ARTICLE + "\n## 日本語\n## Café -- 2!\n### Café -- 2!\n## Café -- 2!\n## !!!\n",
        encoding="utf-8",
    )
    locators = ("#6", "#5", "#3", "#4.1", "#4")
    completed = git_kb(
        "curate",
        "complete",
        run,
        "front.md",
        "--disposition",
        "incorporated",
        *(f"knowledge/workflow.md{fragment}" for fragment in locators),
    )
    assert completed.returncode == 0, completed.stderr

    finished = git_kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    message = run_git(git_kb.content, "log", "-1", "--format=%B")
    assert (
        "front.md: incorporated -> knowledge/workflow.md#6, knowledge/workflow.md#café----2-2, "
        "knowledge/workflow.md#日本語, knowledge/workflow.md#café----2-1, "
        "knowledge/workflow.md#café----2\n"
    ) in message


def test_finish_publishes_an_article_with_lint_warnings_and_reports_them(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md")
    completed = git_kb(
        "curate",
        "complete",
        run,
        "front.md",
        "--disposition",
        "incorporated",
        "knowledge/workflow.md#1",
    )
    assert completed.returncode == 0, completed.stderr
    article = _article(git_kb)
    article.write_text(
        article.read_text(encoding="utf-8") + "\n## Second\n\nAnother fact.\n",
        encoding="utf-8",
    )

    finished = git_kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    assert ": warning: duplicate H2 text: Second\n" in finished.stdout
    assert "Another fact." in run_git(git_kb.content, "show", "HEAD:knowledge/workflow.md")


def test_a_removed_destination_heading_names_amend_and_amend_fixes_it(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md")
    completed = git_kb(
        "curate",
        "complete",
        run,
        "front.md",
        "--disposition",
        "incorporated",
        "knowledge/workflow.md#1",
    )
    assert completed.returncode == 0, completed.stderr
    renamed = git_kb(
        "edit", "replace", "knowledge/workflow.md#1", stdin="## Renamed\n\nFirst fact."
    )
    assert renamed.returncode == 0, renamed.stderr

    refused = git_kb("curate", "finish", run, "--no-push")
    amended = git_kb("curate", "amend", run, "front.md", "knowledge/workflow.md#2")
    finished = git_kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert refused.stderr == (
        "curate: a destination heading changed for front.md; correct it with: "
        f"kb curate amend {run} front.md LOCATOR...\n"
    )
    assert amended.returncode == 0, amended.stderr
    assert amended.stdout == "Amended: front.md -> knowledge/workflow.md#2\n"
    assert finished.returncode == 0, finished.stderr
    assert _destinations(git_kb, run, "front.md") == [
        {"locator": "knowledge/workflow.md#2", "heading": "Second"}
    ]


def test_amend_refuses_members_that_are_not_completed_with_destinations(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md", "brief.md")
    git_kb(
        "curate",
        "complete",
        run,
        "brief.md",
        "--disposition",
        "ephemeral",
        "--reason",
        "Session detail",
    )

    pending = git_kb("curate", "amend", run, "front.md", "knowledge/workflow.md#1")
    ephemeral = git_kb("curate", "amend", run, "brief.md", "knowledge/workflow.md#1")
    usage = git_kb("curate", "amend", run, "front.md")

    message = "curate: only a completed incorporated or duplicate member can be amended\n"
    assert pending.stderr == message
    assert ephemeral.stderr == message
    assert usage.stderr == "Usage: kb curate amend RUN FILENAME LOCATOR...\n"


def _complete(kb: Kb, run: str, filename: str, disposition: str, *locators: str) -> None:
    result = kb("curate", "complete", run, filename, "--disposition", disposition, *locators)
    assert result.returncode == 0, result.stderr


def _manifest_bytes(kb: Kb, run: str) -> bytes:
    return (kb.content / "observations" / "batches" / f"{run}.json").read_bytes()


def _head_and_index(kb: Kb) -> tuple[str, str]:
    return (
        run_git(kb.content, "rev-parse", "HEAD"),
        run_git(kb.content, "ls-files", "--stage"),
    )


def test_finish_refuses_an_incorporation_whose_edit_was_lost(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md")
    _complete(git_kb, run, "front.md", "incorporated", "knowledge/workflow.md#2")
    _article(git_kb).write_text(ARTICLE, encoding="utf-8")
    manifest = _manifest_bytes(git_kb, run)
    before = _head_and_index(git_kb)

    refused = git_kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert refused.stderr == (
        "curate: knowledge/workflow.md is unchanged since the batch started; write the fact "
        f"with kb edit, or correct it with: kb curate amend {run} front.md LOCATOR...\n"
    )
    assert _head_and_index(git_kb) == before
    assert _manifest_bytes(git_kb, run) == manifest

    _article(git_kb).write_text(BATCH_ARTICLE, encoding="utf-8")
    finished = git_kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    assert run_git(git_kb.content, "show", "HEAD:knowledge/workflow.md") == BATCH_ARTICLE


def test_amend_refuses_an_unchanged_article_for_an_incorporated_member(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md")
    _complete(git_kb, run, "front.md", "incorporated", "knowledge/workflow.md#2")
    manifest = _manifest_bytes(git_kb, run)

    for locators in (
        ["knowledge/infra/nas.md"],
        ["knowledge/infra/nas.md#top"],
        ["knowledge/workflow.md#1", "knowledge/infra/nas.md"],
    ):
        refused = git_kb("curate", "amend", run, "front.md", *locators)
        assert refused.returncode == 1
        assert refused.stderr == (
            "curate: knowledge/infra/nas.md is unchanged since the batch started; write the fact "
            "with kb edit first, or name an article that the batch changed\n"
        )
        assert _manifest_bytes(git_kb, run) == manifest

    amended = git_kb("curate", "amend", run, "front.md", "knowledge/workflow.md#1")
    assert amended.returncode == 0, amended.stderr


def test_finish_refuses_a_destination_that_git_ignores(git_kb: Kb) -> None:
    exclude = git_kb.content / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("knowledge/ignored.md\n", encoding="utf-8")
    run = _batch(git_kb, "front.md")
    (git_kb.content / "knowledge" / "ignored.md").write_text(ARTICLE, encoding="utf-8")
    _complete(git_kb, run, "front.md", "incorporated", "knowledge/ignored.md")
    before = _head_and_index(git_kb)

    refused = git_kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert "knowledge/ignored.md is a destination of front.md" in refused.stderr
    assert f"kb curate amend {run} front.md LOCATOR..." in refused.stderr
    assert _head_and_index(git_kb) == before

    exclude.write_text("", encoding="utf-8")
    finished = git_kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    assert run_git(git_kb.content, "show", "HEAD:knowledge/ignored.md") == ARTICLE


def test_a_new_page_and_a_duplicate_of_unchanged_text_are_published(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md", "known.md")
    _article(git_kb).write_text(ARTICLE, encoding="utf-8")
    (git_kb.content / "knowledge" / "new.md").write_text(ARTICLE, encoding="utf-8")
    _complete(git_kb, run, "front.md", "incorporated", "knowledge/new.md")
    _complete(git_kb, run, "known.md", "duplicate", "knowledge/workflow.md#2")

    finished = git_kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    message = run_git(git_kb.content, "log", "-1", "--format=%B")
    assert "Articles changed:\n- knowledge/new.md (added)\n\n" in message
    assert "known.md: duplicate -> knowledge/workflow.md#second\n" in message


SUBSECTIONS = (
    "---\ntitle: Workflow\nupdated: 2026-10-20\n---\n\n# Workflow\n\n"
    "## First\n\n### Early\n\nEarly fact.\n\n### Late\n\nLate fact.\n"
)


@pytest.mark.parametrize(
    ("article", "removed", "stored", "current", "heading", "anchor"),
    [
        (BATCH_ARTICLE, "## First\n\nFirst fact.\n\n", "2", "1", "Second", "second"),
        (SUBSECTIONS, "### Early\n\nEarly fact.\n\n", "1.2", "1.1", "Late", "late"),
    ],
    ids=["h2", "h3"],
)
def test_finish_follows_a_heading_whose_old_number_is_gone(
    git_kb: Kb, article: str, removed: str, stored: str, current: str, heading: str, anchor: str
) -> None:
    run = _batch(git_kb, "front.md")
    _article(git_kb).write_text(article, encoding="utf-8")
    _complete(git_kb, run, "front.md", "incorporated", f"knowledge/workflow.md#{stored}")
    assert removed in article
    _article(git_kb).write_text(article.replace(removed, ""), encoding="utf-8")

    finished = git_kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    assert (
        f"Renumbered destination: front.md: knowledge/workflow.md#{stored} -> "
        f"knowledge/workflow.md#{current} | {heading}\n"
    ) in finished.stdout
    assert _destinations(git_kb, run, "front.md") == [
        {"locator": f"knowledge/workflow.md#{current}", "heading": heading}
    ]
    message = run_git(git_kb.content, "log", "-1", "--format=%B")
    assert f"front.md: incorporated -> knowledge/workflow.md#{anchor}\n" in message


@pytest.mark.parametrize("problem", ["ambiguous", "other-level", "collapsed", "missing"])
def test_finish_names_amend_for_a_destination_it_cannot_follow(git_kb: Kb, problem: str) -> None:
    run = _batch(git_kb, "front.md")
    article = _article(git_kb)
    repeated = BATCH_ARTICLE.replace("## First", "## Second")
    if problem == "collapsed":
        article.write_text(repeated, encoding="utf-8")
        locators = ["knowledge/workflow.md#1", "knowledge/workflow.md#2"]
    else:
        locators = ["knowledge/workflow.md#2"]
    _complete(git_kb, run, "front.md", "incorporated", *locators)
    if problem == "ambiguous":
        article.write_text(
            repeated.replace("# Workflow\n\n", "# Workflow\n\n## A\n\n## B\n\n"), encoding="utf-8"
        )
    elif problem == "other-level":
        article.write_text(BATCH_ARTICLE.replace("## Second", "### Second"), encoding="utf-8")
    elif problem == "collapsed":
        article.write_text(repeated.replace("## Second\n\nFirst fact.\n\n", ""), encoding="utf-8")
    else:
        article.unlink()
    manifest = _manifest_bytes(git_kb, run)
    before = _head_and_index(git_kb)

    refused = git_kb("curate", "finish", run, "--no-push")

    reason = (
        "no such destination: knowledge/workflow.md#2"
        if problem == "missing"
        else "a destination heading changed for front.md"
    )
    assert refused.returncode == 1
    assert refused.stderr == (
        f"curate: {reason}; correct it with: kb curate amend {run} front.md LOCATOR...\n"
    )
    assert _manifest_bytes(git_kb, run) == manifest
    assert _head_and_index(git_kb) == before


@pytest.mark.parametrize(
    "blocker",
    [
        "unrelated-file",
        "lint-error",
        "ignored-destination",
        "filtered-heading",
        "content-hook",
    ],
)
def test_a_refused_finish_leaves_a_moved_destination_as_recorded(git_kb: Kb, blocker: str) -> None:
    exclude = git_kb.content / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("knowledge/ignored.md\n", encoding="utf-8")
    run = _batch(git_kb, "front.md", "other.md")
    (git_kb.content / "knowledge" / "ignored.md").write_text(ARTICLE, encoding="utf-8")
    _complete(git_kb, run, "front.md", "incorporated", "knowledge/workflow.md#2")
    other = "knowledge/ignored.md" if blocker == "ignored-destination" else "knowledge/workflow.md"
    _complete(git_kb, run, "other.md", "incorporated", other)
    moved = BATCH_ARTICLE.replace("## First", "## Zeroth\n\nText.\n\n## First")
    _article(git_kb).write_text(moved, encoding="utf-8")
    extra = git_kb.content / "extra.txt"
    hook = git_kb.content / ".git" / "hooks" / "pre-commit"
    if blocker == "unrelated-file":
        extra.write_text("Unrelated.\n", encoding="utf-8")
    elif blocker == "lint-error":
        _article(git_kb).write_text(moved + "\n[Gone](missing.md)\n", encoding="utf-8")
    elif blocker == "filtered-heading":
        _rename_second_when_staged(git_kb)
    elif blocker == "content-hook":
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
    manifest = _manifest_bytes(git_kb, run)
    before = _head_and_index(git_kb)

    refused = git_kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert "Renumbered destination" not in refused.stdout
    assert _manifest_bytes(git_kb, run) == manifest
    assert _head_and_index(git_kb) == before

    extra.unlink(missing_ok=True)
    _article(git_kb).write_text(moved, encoding="utf-8")
    exclude.write_text("", encoding="utf-8")
    if blocker == "filtered-heading":
        run_git(git_kb.content, "config", "--unset", "filter.replace.clean")
    elif blocker == "content-hook":
        hook.unlink()
    finished = git_kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    assert finished.stdout.count("Renumbered destination: front.md: ") == 1
    assert _destinations(git_kb, run, "front.md") == [
        {"locator": "knowledge/workflow.md#3", "heading": "Second"}
    ]
    assert run_git(git_kb.content, "rev-list", "--count", f"{before[0].strip()}..HEAD") == "1\n"


def _replace_when_staged(kb: Kb, path: str, old: str, new: str) -> None:
    """Install a clean filter that commits path with old replaced by new."""
    script = f"import sys; sys.stdout.write(sys.stdin.read().replace({old!r}, {new!r}))"
    command = shlex.join([Path(sys.executable).as_posix(), "-c", script])
    run_git(kb.content, "config", "filter.replace.clean", command)
    attributes = kb.content / ".git" / "info" / "attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text(f"{path} filter=replace\n", encoding="utf-8")


def _rename_second_when_staged(kb: Kb) -> None:
    _replace_when_staged(kb, "knowledge/workflow.md", "## Second", "## Other")


@pytest.mark.parametrize("disposition", ["incorporated", "duplicate"])
def test_finish_refuses_a_heading_that_the_staged_article_lacks(
    git_kb: Kb, disposition: str
) -> None:
    run = _batch(git_kb, "front.md")
    _complete(git_kb, run, "front.md", disposition, "knowledge/workflow.md#2")
    _rename_second_when_staged(git_kb)
    manifest = _manifest_bytes(git_kb, run)
    before = _head_and_index(git_kb)

    refused = git_kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert 'would not hold knowledge/workflow.md#2 under the heading "Second"' in refused.stderr
    assert f"kb curate amend {run} front.md LOCATOR..." in refused.stderr
    assert _manifest_bytes(git_kb, run) == manifest
    assert _head_and_index(git_kb) == before

    run_git(git_kb.content, "config", "--unset", "filter.replace.clean")
    finished = git_kb("curate", "finish", run, "--no-push")
    assert finished.returncode == 0, finished.stderr


def test_a_mode_change_does_not_let_finish_renumber_and_then_refuse(git_kb: Kb) -> None:
    run = _batch(git_kb, "front.md", "known.md")
    nas = git_kb.content / "knowledge" / "infra" / "nas.md"
    original = nas.read_bytes()
    nas.write_bytes(original + b"\nWritten in the batch.\n")
    _complete(git_kb, run, "front.md", "incorporated", "knowledge/infra/nas.md")
    _complete(git_kb, run, "known.md", "duplicate", "knowledge/workflow.md#2")
    nas.write_bytes(original)
    nas.chmod(0o755)
    _article(git_kb).write_text(
        BATCH_ARTICLE.replace("## First", "## Zeroth\n\nText.\n\n## First"), encoding="utf-8"
    )
    manifest = _manifest_bytes(git_kb, run)
    before = _head_and_index(git_kb)

    refused = git_kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert "knowledge/infra/nas.md is unchanged since the batch started" in refused.stderr
    assert _manifest_bytes(git_kb, run) == manifest
    assert _head_and_index(git_kb) == before


@pytest.mark.parametrize(
    "destination",
    [
        {"locator": "knowledge/workflow.md", "heading": None},
        {"locator": "knowledge/workflow.md#top", "heading": "Workflow"},
    ],
    ids=["whole-article", "lead"],
)
def test_a_recorded_duplicate_must_name_a_numbered_section(
    git_kb: Kb, destination: dict[str, str | None]
) -> None:
    run = _batch(git_kb, "front.md")
    _complete(git_kb, run, "front.md", "duplicate", "knowledge/workflow.md#2")
    manifest = git_kb.content / "observations" / "batches" / f"{run}.json"
    batch = json.loads(manifest.read_text(encoding="utf-8"))
    batch["members"][0]["destinations"] = [destination]
    manifest.write_text(json.dumps(batch, indent=2) + "\n", encoding="utf-8")
    before = _head_and_index(git_kb)

    refused = git_kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert "duplicate member needs numbered section destinations" in refused.stderr
    assert _head_and_index(git_kb) == before


@pytest.mark.parametrize("record", ["archived/front.md", "batches/{run}.json"])
def test_finish_refuses_to_leave_out_an_ignored_record(git_kb: Kb, record: str) -> None:
    run = _batch(git_kb, "front.md")
    _complete(git_kb, run, "front.md", "incorporated", "knowledge/workflow.md#2")
    path = "observations/" + record.format(run=run)
    exclude = git_kb.content / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text(f"{path}\n", encoding="utf-8")
    before = _head_and_index(git_kb)

    refused = git_kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert f"the commit does not contain {path}" in refused.stderr
    assert _head_and_index(git_kb) == before

    exclude.write_text("", encoding="utf-8")
    finished = git_kb("curate", "finish", run, "--no-push")
    assert finished.returncode == 0, finished.stderr
    assert run_git(git_kb.content, "cat-file", "-t", f"HEAD:{path}") == "blob\n"


@pytest.mark.parametrize(
    ("record", "old", "new"),
    [
        ("archived/front.md", "Evidence for", "Nothing for"),
        ("batches/{run}.json", "workflow.md#3", "workflow.md#1"),
        ("batches/{run}.json", "{", "["),
    ],
    ids=["archive", "manifest", "unreadable-manifest"],
)
def test_finish_refuses_a_record_that_a_filter_changes(
    git_kb: Kb, record: str, old: str, new: str
) -> None:
    run = _batch(git_kb, "front.md")
    _complete(git_kb, run, "front.md", "incorporated", "knowledge/workflow.md#2")
    _article(git_kb).write_text(
        BATCH_ARTICLE.replace("## First", "## Zeroth\n\nText.\n\n## First"), encoding="utf-8"
    )
    path = "observations/" + record.format(run=run)
    _replace_when_staged(git_kb, path, old, new)
    manifest = _manifest_bytes(git_kb, run)
    before = _head_and_index(git_kb)

    refused = git_kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert f"differs from the validated content: {path}; check the Git filters" in refused.stderr
    assert _manifest_bytes(git_kb, run) == manifest
    assert _head_and_index(git_kb) == before


def test_finish_accepts_an_archive_whose_line_endings_git_normalizes(git_kb: Kb) -> None:
    (git_kb.content / ".gitattributes").write_text("* text=auto eol=lf\n", encoding="utf-8")
    pending = git_kb.content / "observations" / "pending" / "crlf.md"
    pending.write_bytes(b"---\r\ntitle: crlf\r\ncreated: 2026-10-24\r\n---\r\n\r\nEvidence.\r\n")
    run_git(git_kb.content, "add", "--all")
    run_git(git_kb.content, "commit", "-q", "-m", "Add an observation with CRLF")
    run = _batch(git_kb, "front.md")
    assert git_kb("curate", "defer", run, "front.md", "--reason", "Later").returncode == 0
    assert git_kb("curate", "finish", run, "--no-push").returncode == 0
    started = git_kb("curate", "start", "--no-sync", "--max-bytes", "100000", "crlf.md")
    match = RUN_RE.search(started.stdout)
    assert match is not None, started.stderr
    _complete(git_kb, match.group(1), "crlf.md", "duplicate", "knowledge/workflow.md#2")
    archive = git_kb.content / "observations" / "archived" / "crlf.md"
    assert b"\r\n" in archive.read_bytes()

    finished = git_kb("curate", "finish", match.group(1), "--no-push")

    assert finished.returncode == 0, finished.stderr
