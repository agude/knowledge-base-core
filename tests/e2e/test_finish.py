"""End-to-end tests for `kb curate finish`: validate, commit the publication set once, push."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from .harness import (
    FIXTURE_TRANSCRIPTS,
    Kb,
    make_linked_worktree_kb,
    make_remote_git_kb,
    make_subdirectory_kb,
    run_git,
)

RUN_RE = re.compile(r"Created batch: ([0-9]{8}T[0-9]{6}-[0-9a-f]{8})\n")
REVIEW_RE = re.compile(r"kb curate rebase ([0-9]{8}T[0-9]{6}-[0-9a-f]{8}) ([0-9a-f]{40})")
COMMIT_RE = re.compile(r"Commit: ([0-9a-f]{40})\n")
ARTICLE = (
    "---\ntitle: Workflow evidence\nupdated: 2026-10-20\n---\n"
    "# Workflow evidence\n\n## 1. Incorporated fact\n\nA durable workflow fact.\n\n"
    "## 2. Duplicate fact\n\nA repeated durable fact.\n"
)
QUESTION = "questions/open/20261001T090000-bbbb2222.md"
RESOLVED = "questions/resolved/20261001T090000-bbbb2222.md"


def _head(kb: Kb) -> str:
    return run_git(kb.content, "rev-parse", "HEAD").strip()


def _origin_head(kb: Kb) -> str:
    assert kb.origin is not None
    return run_git(kb.origin, "rev-parse", "refs/heads/main").strip()


def _published_text(kb: Kb, path: str) -> str:
    assert kb.origin is not None
    return run_git(kb.origin, "show", f"refs/heads/main:{path}")


def _batch_base(kb: Kb, run: str) -> str | None:
    return (
        run_git(
            kb.content,
            "for-each-ref",
            "--format=%(objectname)",
            f"refs/kb/curate/{run}/base",
        ).strip()
        or None
    )


def _reviewed_sha(stderr: str, run: str) -> str:
    match = re.search(rf"kb curate rebase {re.escape(run)} ([0-9a-f]{{40}})", stderr)
    assert match is not None, stderr
    return match.group(1)


def _commit_count(kb: Kb) -> int:
    return int(run_git(kb.content, "rev-list", "--count", "HEAD").strip())


def _clone(kb: Kb, name: str) -> Path:
    assert kb.origin is not None
    destination = kb.home / name
    run_git(kb.home, "clone", "-q", str(kb.origin), str(destination))
    return destination


def _push_from(clone: Path, relative: str, text: str) -> None:
    path = clone / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    run_git(clone, "add", "--", relative)
    run_git(clone, "commit", "-q", "-m", f"Change {relative}")
    run_git(clone, "push", "-q", "origin", "main")


def _settled_batch(kb: Kb) -> str:
    """A committed fixture with one batch that holds every outcome and resolves a question."""
    pending = kb.content / "observations" / "pending"
    names = ["incorporated.md", "duplicate.md", "ephemeral.md", "deferred.md", "dropped.md"]
    for name in names:
        (pending / name).write_text(
            f"---\ntitle: {name}\ncreated: 2026-10-24\n---\n\n## 1. Evidence\n\n"
            f"Evidence for {name}.\n",
            encoding="utf-8",
        )
    (kb.content / "knowledge/workflow.md").write_text(ARTICLE, encoding="utf-8")
    run_git(kb.content, "add", "--all")
    run_git(kb.content, "commit", "-q", "-m", "Prepare settled batch fixture")
    started = kb("curate", "start", "--no-sync", "--max-bytes", "100000", *names)
    assert started.returncode == 0, started.stderr
    run_id = RUN_RE.search(started.stdout)
    assert run_id is not None, started.stdout
    run = run_id.group(1)
    # Changed after selection, so the publication set includes the article.
    (kb.content / "knowledge/workflow.md").write_text(
        ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, confirmed."),
        encoding="utf-8",
    )
    (pending / "dropped.md").unlink()
    steps = [
        ("complete", "incorporated.md", "--disposition", "incorporated", "knowledge/workflow.md"),
        ("complete", "duplicate.md", "--disposition", "duplicate", "knowledge/workflow.md#2"),
        (
            "complete",
            "ephemeral.md",
            "--disposition",
            "ephemeral",
            "--reason",
            "Session-only detail",
        ),
        ("defer", "deferred.md", "--reason", "Need owner input"),
        ("drop", "dropped.md", "--reason", "Input was removed externally"),
    ]
    for verb, *arguments in steps:
        result = kb("curate", verb, run, *arguments)
        assert result.returncode == 0, result.stderr
    before_resolve = _head(kb)
    resolved = kb(
        "resolve",
        QUESTION,
        "--answer",
        "The local workflow retains a reusable example.",
        "--destination",
        "knowledge/workflow.md#1",
    )
    assert resolved.returncode == 0, resolved.stderr
    assert resolved.stdout == (
        f"Resolved: {QUESTION} -> {RESOLVED}\n"
        f"Not committed: kb curate finish {run} will include it.\n"
    )
    assert _head(kb) == before_resolve
    assert kb.git("diff", "--cached", "--name-only") == ""
    return run


def _page_batch(kb: Kb, *pages: str) -> str:
    started = kb("curate", "start", "--pages", *pages)
    assert started.returncode == 0, started.stderr
    run_id = RUN_RE.search(started.stdout)
    assert run_id is not None, started.stdout
    return run_id.group(1)


def test_start_records_base_commit_in_local_ref(remote_git_kb: Kb) -> None:
    _seed_workflow_page(remote_git_kb)

    run = _page_batch(remote_git_kb, "knowledge/workflow.md")

    assert _batch_base(remote_git_kb, run) == _head(remote_git_kb)


def _seed_workflow_page(kb: Kb) -> None:
    path = kb.content / "knowledge/workflow.md"
    path.write_text(ARTICLE, encoding="utf-8")
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Add workflow page")
    if kb.origin is not None:
        run_git(kb.content, "push", "-q", "origin", "main")


def _changed_paths(kb: Kb, commit: str) -> set[str]:
    output = run_git(kb.content, "show", "--name-only", "--no-renames", "--format=", commit)
    return {line for line in output.splitlines() if line}


def test_finish_commits_the_publication_set_once_and_publishes_it(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    before = _head(kb)
    count = _commit_count(kb)

    result = kb("curate", "finish", run)

    assert result.returncode == 0, result.stderr
    commit = COMMIT_RE.search(result.stdout)
    assert commit is not None, result.stdout
    assert commit.group(1) == _head(kb)
    assert "Published: origin/main\n" in result.stdout
    assert _origin_head(kb) == _head(kb)
    assert _batch_base(kb, run) is None
    assert _commit_count(kb) == count + 1
    assert run_git(kb.content, "rev-parse", "HEAD^").strip() == before
    assert _changed_paths(kb, "HEAD") == {
        "knowledge/workflow.md",
        f"observations/batches/{run}.json",
        "observations/archived/incorporated.md",
        "observations/archived/duplicate.md",
        "observations/archived/ephemeral.md",
        "observations/pending/incorporated.md",
        "observations/pending/duplicate.md",
        "observations/pending/ephemeral.md",
        "observations/pending/dropped.md",
        QUESTION,
        RESOLVED,
    }
    status = kb("curate", "status", run)
    assert status.returncode == 0, status.stderr
    assert f"Batch is published as {_head(kb)}." in status.stdout


def test_finish_supports_a_content_subdirectory_in_a_linked_worktree(git_kb: Kb) -> None:
    nested = make_linked_worktree_kb(make_subdirectory_kb(git_kb))
    run = _settled_batch(nested)

    result = nested("curate", "finish", run, "--no-push")

    assert result.returncode == 0, result.stderr
    assert "Published locally; no origin configured" in result.stdout
    assert run_git(nested.content, "status", "--porcelain", "--untracked-files=all") == ""

    gap = nested(
        "gap", "--title", "Retired workflow?", "--body", "Confirm its status.", "--context", "infra"
    )
    assert gap.returncode == 0, gap.stderr
    relative = gap.stdout.removeprefix("Wrote: ").strip()
    before = _head(nested)
    resolved = nested("resolve", relative, "--answer", "Retired.", "--obsolete")
    assert resolved.returncode == 0, resolved.stderr
    assert nested.git("rev-parse", "HEAD^").strip() == before
    assert nested.git("status", "--porcelain") == ""


def test_finish_does_not_treat_paths_outside_content_as_publication_paths(git_kb: Kb) -> None:
    nested = make_subdirectory_kb(git_kb)
    run = _settled_batch(nested)
    outside = nested.content.parent / "knowledge" / "outside.md"
    outside.write_text("Outside the configured content root.\n", encoding="utf-8")

    result = nested("curate", "finish", run, "--no-push")

    assert result.returncode == 1
    assert "uncommitted changes outside the batch: ../knowledge/outside.md" in result.stderr
    assert outside.read_text(encoding="utf-8") == "Outside the configured content root.\n"
    assert run_git(nested.content, "status", "--porcelain", "--untracked-files=all")


def test_the_commit_message_renders_every_outcome_and_the_resolved_question(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)

    assert kb("curate", "finish", run).returncode == 0
    message = run_git(kb.content, "log", "-1", "--format=%B")

    assert message.startswith(
        f"Curate {run}: 1 incorporated, 1 duplicate, 1 ephemeral, 1 deferred, 1 dropped\n"
    )
    assert "Articles changed:\n- knowledge/workflow.md (modified)\n" in message
    assert "- incorporated.md: incorporated -> knowledge/workflow.md" in message
    article = run_git(kb.content, "show", "HEAD:knowledge/workflow.md")
    assert "sources:" not in article
    assert "<!-- kb-section:" not in article
    assert "- duplicate.md: duplicate -> knowledge/workflow.md#2-duplicate-fact\n" in message
    assert "- ephemeral.md: ephemeral (Session-only detail)\n" in message
    assert "- deferred.md: deferred (Need owner input)\n" in message
    assert "- dropped.md: dropped (Input was removed externally)\n" in message
    assert f"Questions resolved:\n- {RESOLVED}\n" in message


def test_a_renamed_article_is_named_as_a_rename_in_the_commit_message(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    extra = ARTICLE.replace("Workflow evidence", "Extra evidence")
    (kb.content / "knowledge/extra.md").write_text(extra, encoding="utf-8")
    run_git(kb.content, "add", "--", "knowledge/extra.md")
    run_git(kb.content, "commit", "-q", "-m", "Add extra article", "--", "knowledge/extra.md")
    run = _settled_batch(kb)
    (kb.content / "knowledge/extra.md").rename(kb.content / "knowledge/moved.md")

    result = kb("curate", "finish", run)

    assert result.returncode == 0, result.stderr
    message = run_git(kb.content, "log", "-1", "--format=%B")
    assert "- knowledge/moved.md (renamed from knowledge/extra.md)\n" in message
    assert "knowledge/extra.md (deleted)" not in message


def test_repeating_finish_after_publication_reports_it_and_makes_no_commit(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    assert kb("curate", "finish", run).returncode == 0
    commit = _head(kb)
    count = _commit_count(kb)

    repeated = kb("curate", "finish", run)

    assert repeated.returncode == 0, repeated.stderr
    assert repeated.stdout == f"Already published: {commit}\n"
    assert _commit_count(kb) == count


def test_a_batch_with_only_deferred_members_commits_just_its_manifest(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    name = "deferred-only.md"
    (kb.content / "observations" / "pending" / name).write_text(
        "---\ntitle: Deferred\ncreated: 2026-10-24\n---\n\nA note.\n", encoding="utf-8"
    )
    run_git(kb.content, "add", "--all")
    run_git(kb.content, "commit", "-q", "-m", "Add deferred-only input")
    started = kb("curate", "start", "--no-sync", "--max-bytes", "100000", name)
    run = RUN_RE.search(started.stdout)
    assert run is not None, started.stdout
    assert kb("curate", "defer", run.group(1), name, "--reason", "Wait").returncode == 0

    result = kb("curate", "finish", run.group(1))

    assert result.returncode == 0, result.stderr
    assert _changed_paths(kb, "HEAD") == {f"observations/batches/{run.group(1)}.json"}


def test_an_invalid_article_refuses_publication_and_writes_nothing(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    (kb.content / "knowledge/workflow.md").write_text(ARTICLE + "\n# Second\n", encoding="utf-8")
    head = _head(kb)
    status = kb.git("status", "--porcelain")

    result = kb("curate", "finish", run)

    assert result.returncode == 1
    assert "knowledge/workflow.md:1: warning: V3:" in result.stdout
    assert "validation refused publication; nothing was written" in result.stderr
    assert "second H1" in result.stderr
    assert _head(kb) == head
    assert kb.git("diff", "--cached", "--name-only") == ""
    assert kb.git("status", "--porcelain") == status


def test_a_pending_arrival_outside_the_batch_refuses_publication(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    (kb.content / "observations/pending/new-arrival.md").write_text(
        "---\ntitle: New\ncreated: 2026-10-28\n---\n\nOutside the batch.\n", encoding="utf-8"
    )
    head = _head(kb)

    result = kb("curate", "finish", run)

    assert result.returncode == 1
    assert (
        "curate: uncommitted changes outside the batch: observations/pending/new-arrival.md"
        in result.stderr
    )
    assert _head(kb) == head


def test_dirty_paths_are_listed_up_to_eight_then_counted(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    for number in range(10):
        path = kb.content / "scratch" / f"note-{number:02d}.txt"
        path.parent.mkdir(exist_ok=True)
        path.write_text("scratch\n", encoding="utf-8")

    result = kb("curate", "finish", run)

    assert result.returncode == 1
    assert "scratch/note-00.txt, scratch/note-01.txt" in result.stderr
    assert "scratch/note-07.txt, and 2 more" in result.stderr


def test_staged_changes_refuse_finish_and_stay_staged(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    (kb.content / "scratch.txt").write_text("staged\n", encoding="utf-8")
    run_git(kb.content, "add", "--", "scratch.txt")

    result = kb("curate", "finish", run)

    assert result.returncode == 1
    assert "the index has staged changes: scratch.txt" in result.stderr
    assert run_git(kb.content, "diff", "--cached", "--name-only").strip() == "scratch.txt"


def test_an_unsettled_batch_is_refused(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    name = "open.md"
    (kb.content / "observations" / "pending" / name).write_text(
        "---\ntitle: Open\ncreated: 2026-10-24\n---\n\nA note.\n", encoding="utf-8"
    )
    run_git(kb.content, "add", "--all")
    run_git(kb.content, "commit", "-q", "-m", "Add open input")
    started = kb("curate", "start", "--no-sync", "--max-bytes", "100000", name)
    run = RUN_RE.search(started.stdout)
    assert run is not None, started.stdout

    result = kb("curate", "finish", run.group(1))

    assert result.returncode == 1
    assert f"batch has pending work; run: kb curate status {run.group(1)}" in result.stderr


def test_an_interrupted_archive_refuses_finish_and_names_the_completion(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    name = "interrupted.md"
    (kb.content / "observations" / "pending" / name).write_text(
        "---\ntitle: Interrupted\ncreated: 2026-10-24\n---\n\nA note.\n", encoding="utf-8"
    )
    run_git(kb.content, "add", "--all")
    run_git(kb.content, "commit", "-q", "-m", "Add interrupted input")
    started = kb("curate", "start", "--no-sync", "--max-bytes", "100000", name)
    run = RUN_RE.search(started.stdout)
    assert run is not None, started.stdout
    script = (
        "from kb import cli\n"
        "from kb.commands import curate\n"
        "def interrupt(*_args, **_kwargs):\n"
        "    raise OSError('injected interruption')\n"
        "curate.publish_archive = interrupt\n"
        f"raise SystemExit(cli.main({['curate', 'complete', run.group(1), name, '--disposition', 'ephemeral', '--reason', 'Stopped']!r}))\n"
    )
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=kb.home,
        env=kb.environment({}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )

    result = kb("curate", "finish", run.group(1))

    assert result.returncode == 1
    assert "archive is interrupted for interrupted.md; resume: kb curate complete" in result.stderr


def test_a_detached_head_and_a_missing_origin_refuse_before_writing(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    run_git(kb.content, "checkout", "-q", "--detach")
    head = _head(kb)

    detached = kb("curate", "finish", run)

    assert detached.returncode == 1
    assert "HEAD is detached" in detached.stderr
    assert _head(kb) == head


def test_finish_without_origin_requires_no_push(git_kb: Kb) -> None:
    run = _settled_batch(git_kb)
    head = _head(git_kb)

    refused = git_kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "no origin remote; use --no-push to commit locally" in refused.stderr
    assert _head(git_kb) == head

    local = git_kb("curate", "finish", run, "--no-push")

    assert local.returncode == 0, local.stderr
    assert "Published locally; no origin configured\n" in local.stdout
    assert _head(git_kb) != head
    assert _batch_base(git_kb, run) is None


def test_abandon_removes_an_untouched_batch_and_base_ref(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _page_batch(kb, "knowledge/workflow.md")
    assert _batch_base(kb, run) == _head(kb)

    removed = kb("curate", "abandon", run)

    assert removed.returncode == 0, removed.stderr
    assert f"Abandoned batch {run}." in removed.stdout
    assert not (kb.content / "observations/batches" / f"{run}.json").exists()
    assert _batch_base(kb, run) is None


@pytest.mark.parametrize("holder", ["branch", "stash", "rebase"])
def test_abandon_refuses_while_another_git_state_holds_the_batch(
    remote_git_kb: Kb, holder: str
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    workflow = "knowledge/workflow.md"
    other = "knowledge/other.md"
    other_text = "---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\nOther text.\n"
    (kb.content / other).write_text(other_text, encoding="utf-8")
    run_git(kb.content, "add", "--", other)
    run_git(kb.content, "commit", "-qm", "Add other page")
    run_git(kb.content, "push", "-q", "origin", "main")
    base = _head(kb)
    if holder == "rebase":
        writer = _clone(kb, "writer")
        (kb.content / other).write_text(
            other_text.replace("Other text.", "Local hand edit."), encoding="utf-8"
        )
        run_git(kb.content, "add", "--", other)
        run_git(kb.content, "commit", "-qm", "Edit other page locally")
        _push_from(writer, other, other_text.replace("Other text.", "Upstream hand edit."))

    run = _page_batch(kb, workflow)
    (kb.content / workflow).write_text(ARTICLE + "\nBatch edit.\n", encoding="utf-8")
    if holder == "stash":
        run_git(kb.content, "stash", "push", "-q", "-u")
    else:
        committed = kb("curate", "finish", run, "--no-push")
        assert committed.returncode == 0, committed.stderr
        if holder == "branch":
            run_git(kb.content, "checkout", "-qb", "side", base)
        else:
            stopped = kb("curate", "rebase", run, _origin_head(kb))
            assert stopped.returncode == 1
            assert "stopped" in stopped.stderr

    before = _batch_base(kb, run)
    abandoned = kb("curate", "abandon", run)

    assert abandoned.returncode == 1
    expected = "a rebase is in progress" if holder == "rebase" else "still holds batch"
    assert expected in abandoned.stderr
    assert _batch_base(kb, run) == before


def test_abandon_and_doctor_find_batch_in_linked_subdirectory_worktree(
    tmp_path: Path,
) -> None:
    main = make_subdirectory_kb(make_remote_git_kb(tmp_path), name="content")
    linked = make_linked_worktree_kb(main)
    (linked.content / "knowledge/workflow.md").write_text(ARTICLE, encoding="utf-8")
    run_git(linked.content, "add", "knowledge/workflow.md")
    run_git(linked.content, "commit", "-q", "-m", "Add workflow page")
    run = _page_batch(linked, "knowledge/workflow.md")

    assert (linked.content / "observations/batches" / f"{run}.json").is_file()
    diagnosis = main("doctor")
    assert f"orphaned curation ref refs/kb/curate/{run}" not in diagnosis.stdout
    refs_before = _batch_base(main, run)

    abandoned = main("curate", "abandon", run)

    assert abandoned.returncode == 1
    assert "open in another worktree" in abandoned.stderr
    assert _batch_base(main, run) == refs_before


def test_abandon_refuses_to_remove_a_batch_with_worktree_edits(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _page_batch(kb, "knowledge/workflow.md")
    page = kb.content / "knowledge/workflow.md"
    page.write_text(ARTICLE + "\nKeep this draft.\n", encoding="utf-8")

    refused = kb("curate", "abandon", run)

    assert refused.returncode == 1
    assert "cannot abandon a batch with worktree changes" in refused.stderr
    assert (kb.content / "observations/batches" / f"{run}.json").is_file()
    assert _batch_base(kb, run) == _head(kb)


def test_a_rejecting_commit_hook_leaves_the_worktree_and_index_intact(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    hook = kb.content / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'hook: refused by test' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    head = _head(kb)
    worktree = (kb.content / "knowledge/workflow.md").read_bytes()
    manifest = kb.content / "observations" / "batches" / f"{run}.json"
    manifest_bytes = manifest.read_bytes()

    result = kb("curate", "finish", run)

    assert result.returncode == 1
    assert "hook: refused by test" in result.stderr
    assert "commit failed" in result.stderr
    assert _head(kb) == head
    assert kb.git("diff", "--cached", "--name-only") == ""
    assert (kb.content / "knowledge/workflow.md").read_bytes() == worktree
    assert manifest.read_bytes() == manifest_bytes


def test_a_behind_origin_is_rebased_then_published(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    writer = _clone(kb, "writer")
    _push_from(writer, "knowledge/infra/nas.md", "# NAS\n\nRemote change.\n")

    result = kb("curate", "finish", run)

    assert result.returncode == 0, result.stderr
    assert "Published: origin/main\n" in result.stdout
    assert _origin_head(kb) == _head(kb)
    match = COMMIT_RE.search(result.stdout)
    assert match is not None
    assert match.group(1) == _head(kb)
    assert kb("curate", "finish", run).stdout == f"Already published: {_head(kb)}\n"


def test_a_rejected_push_keeps_the_commit_and_resumes_without_another(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    assert kb.origin is not None
    run = _settled_batch(kb)
    reject = kb.origin / "hooks" / "pre-receive"
    reject.write_text("#!/bin/sh\necho refused >&2\nexit 1\n", encoding="utf-8")
    reject.chmod(0o755)

    failed = kb("curate", "finish", run)

    assert failed.returncode == 1
    assert "sync: push origin/main failed" in failed.stderr
    assert (
        f"Committed locally; not published. Resolve the cause, then run: kb curate finish {run}"
        in failed.stderr
    )
    commit = _head(kb)
    count = _commit_count(kb)
    reject.unlink()

    resumed = kb("curate", "finish", run)

    assert resumed.returncode == 0, resumed.stderr
    assert "Published: origin/main\n" in resumed.stdout
    assert _origin_head(kb) == commit
    assert _commit_count(kb) == count


def test_no_push_commits_locally_and_a_later_finish_publishes_it(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    origin_before = _origin_head(kb)

    local = kb("curate", "finish", run, "--no-push")

    assert local.returncode == 0, local.stderr
    assert "Committed locally; not published\n" in local.stdout
    assert _origin_head(kb) == origin_before
    commit = _head(kb)
    count = _commit_count(kb)
    again = kb("curate", "finish", run, "--no-push")
    assert again.returncode == 0, again.stderr
    assert "Committed locally; not published\n" in again.stdout
    assert _commit_count(kb) == count

    published = kb("curate", "finish", run)

    assert published.returncode == 0, published.stderr
    assert "Published: origin/main\n" in published.stdout
    assert _origin_head(kb) == commit
    assert _commit_count(kb) == count


def test_an_interruption_between_commit_and_push_is_reported_and_resumed(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    script = (
        "from kb import cli\n"
        "from kb import remote\n"
        "def stop(*_args, **_kwargs):\n"
        "    raise SystemExit(3)\n"
        "remote.integrate = stop\n"
        f"raise SystemExit(cli.main({['curate', 'finish', run]!r}))\n"
    )
    interrupted = subprocess.run(
        [sys.executable, "-c", script],
        cwd=kb.home,
        env=kb.environment({}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert interrupted.returncode == 3, interrupted.stderr
    commit = _head(kb)
    assert _origin_head(kb) != commit

    status = kb("curate", "status", run)

    assert status.returncode == 0, status.stderr
    assert (
        f"Committed locally; not published: {commit}. Run: kb curate finish {run}" in status.stdout
    )

    resumed = kb("curate", "finish", run)

    assert resumed.returncode == 0, resumed.stderr
    assert "Published: origin/main\n" in resumed.stdout
    assert _origin_head(kb) == commit


def test_status_of_a_finished_batch_reports_its_publication(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    assert kb("curate", "finish", run).returncode == 0

    status = kb("curate", "status", run)

    assert status.returncode == 0, status.stderr
    assert f"Batch is published as {_head(kb)}." in status.stdout


def test_finish_refuses_an_unknown_batch_and_takes_usage_errors(remote_git_kb: Kb) -> None:
    missing = remote_git_kb("curate", "finish", "20261028T120000-deadbeef")
    assert missing.returncode == 1
    assert "batch not found: 20261028T120000-deadbeef" in missing.stderr
    usage = remote_git_kb("curate", "finish")
    assert usage.returncode == 1
    assert usage.stderr == "Usage: kb curate finish [RUN] [--no-push]\n"


def test_a_local_hand_commit_to_another_page_does_not_block_finish(git_kb: Kb) -> None:
    kb = git_kb
    run = _settled_batch(kb)
    hand_page = "knowledge/infra/nas.md"
    path = kb.content / hand_page
    path.write_text(path.read_text(encoding="utf-8") + "\nHand edit.\n", encoding="utf-8")
    run_git(kb.content, "add", "--", hand_page)
    run_git(kb.content, "commit", "-q", "-m", "Hand edit NAS page")

    finished = kb("curate", "finish", run, "--no-push")

    assert finished.returncode == 0, finished.stderr
    assert "Published locally; no origin configured" in finished.stdout
    assert _changed_paths(kb, "HEAD") == {
        "knowledge/workflow.md",
        f"observations/batches/{run}.json",
        "observations/archived/incorporated.md",
        "observations/archived/duplicate.md",
        "observations/archived/ephemeral.md",
        "observations/pending/incorporated.md",
        "observations/pending/duplicate.md",
        "observations/pending/ephemeral.md",
        "observations/pending/dropped.md",
        QUESTION,
        RESOLVED,
    }


def test_local_hand_commit_to_the_same_page_refuses_before_commit(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    page = kb.content / "knowledge/workflow.md"
    run_git(kb.content, "checkout", "HEAD", "--", "knowledge/workflow.md")
    hand_edit = ARTICLE.replace("A durable workflow fact.", "A hand-edited workflow fact.")
    page.write_text(hand_edit, encoding="utf-8")
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Hand edit workflow page")
    hand_commit = run_git(kb.content, "rev-parse", "--short", "HEAD").strip()
    page.write_text(hand_edit.replace("A hand-edited", "A re-read and updated"), encoding="utf-8")
    before = _head(kb)

    refused = kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert "knowledge/workflow.md" in refused.stderr
    assert f"local commit: {hand_commit} Hand edit workflow page" in refused.stderr
    assert f"local HEAD: {before}" in refused.stderr
    assert "see: git diff " in refused.stderr
    assert f"..{before} -- knowledge/workflow.md" in refused.stderr
    assert _head(kb) == before
    assert (kb.content / "observations/batches" / f"{run}.json").is_file()
    assert run_git(kb.content, "status", "--porcelain", "--untracked-files=all")


def test_committed_batch_overlap_diff_stops_at_its_parent(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    manifest = json.loads(
        (kb.content / "observations/batches" / f"{run}.json").read_text(encoding="utf-8")
    )
    base = str(manifest["base_commit"])
    page = kb.content / "knowledge/workflow.md"
    hand_edit = ARTICLE.replace("A durable workflow fact.", "A hand-edited workflow fact.")
    page.write_text(hand_edit, encoding="utf-8")
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Hand edit workflow page")
    batch_parent = _head(kb)
    page.write_text(hand_edit + "\nBatch edit after review.\n", encoding="utf-8")
    run_git(kb.content, "add", "--all")
    run_git(kb.content, "commit", "-q", "-m", f"Curate {run}: synthetic committed batch")
    batch_commit = _head(kb)

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "Hand edit workflow page" in refused.stderr
    assert f"see: git diff {base}..{batch_parent} -- knowledge/workflow.md" in refused.stderr
    assert f"..{batch_commit} -- knowledge/workflow.md" not in refused.stderr


def test_an_origin_only_change_to_the_same_page_refuses_before_the_batch_commit(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _settled_batch(kb)
    run_git(kb.content, "push", "-q", "origin", "main")
    writer = _clone(kb, "writer")
    remote_text = ARTICLE + "\n## 3. Remote hand edit\n\nKeep this paragraph.\n"
    _push_from(writer, "knowledge/workflow.md", remote_text)
    remote_commit = run_git(writer, "rev-parse", "--short", "HEAD").strip()
    before = _head(kb)

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "knowledge/workflow.md" in refused.stderr
    full_remote_commit = run_git(writer, "rev-parse", "HEAD").strip()
    assert f"checked origin/main: {full_remote_commit}" in refused.stderr
    assert f"origin/main @ {full_remote_commit}: {remote_commit} Change knowledge/workflow.md" in (
        refused.stderr
    )
    assert "see: git diff " in refused.stderr
    assert f"..{full_remote_commit} -- knowledge/workflow.md" in refused.stderr
    assert f"kb curate rebase {run} {full_remote_commit}" in refused.stderr
    assert _head(kb) == before
    assert _origin_head(kb) != before
    assert "Keep this paragraph." not in (kb.content / "knowledge/workflow.md").read_text(
        encoding="utf-8"
    )
    assert (kb.content / "observations/batches" / f"{run}.json").is_file()


@pytest.mark.parametrize(
    "direction", ["upstream-renames-batch-page", "batch-renames-upstream-page"]
)
def test_renames_overlap_on_either_old_or_new_path(remote_git_kb: Kb, direction: str) -> None:
    kb = remote_git_kb
    old_path = "knowledge/workflow.md"
    new_path = "knowledge/renamed-workflow.md"
    _seed_workflow_page(kb)
    if direction == "upstream-renames-batch-page":
        run = _page_batch(kb, old_path)
        page = kb.content / old_path
        page.write_text(ARTICLE + "\nBatch edit.\n", encoding="utf-8")
        writer = _clone(kb, "writer")
        writer_run = _page_batch(Kb(kb.home, writer, kb.origin), old_path)
        moved = kb("mv", old_path, new_path, cwd=writer, env={"KB_CONTENT": str(writer)})
        assert moved.returncode == 0, moved.stderr
        (writer / "observations/batches" / f"{writer_run}.json").unlink()
        run_git(writer, "add", "--all")
        run_git(writer, "commit", "-q", "-m", "Rename workflow page")
        run_git(writer, "push", "-q", "origin", "main")
    else:
        run = _page_batch(kb, old_path)
        moved = kb("mv", old_path, new_path)
        assert moved.returncode == 0, moved.stderr
        writer = _clone(kb, "writer")
        _push_from(
            writer,
            old_path,
            ARTICLE.replace("A durable workflow fact.", "A hand-edited workflow fact."),
        )
    before = _head(kb)

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert old_path in refused.stderr
    assert new_path in refused.stderr
    expected_subject = (
        "Rename workflow page"
        if direction == "upstream-renames-batch-page"
        else "Change knowledge/workflow.md"
    )
    assert expected_subject in refused.stderr
    assert (kb.content / "observations/batches" / f"{run}.json").is_file()
    assert _head(kb) == before


def test_upstream_deletion_of_a_batch_changed_page_refuses(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _settled_batch(kb)
    writer = _clone(kb, "writer")
    run_git(writer, "rm", "--", "knowledge/workflow.md")
    run_git(writer, "commit", "-q", "-m", "Delete workflow page")
    run_git(writer, "push", "-q", "origin", "main")

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "knowledge/workflow.md" in refused.stderr
    assert "Delete workflow page" in refused.stderr
    assert (kb.content / "knowledge/workflow.md").is_file()
    assert (kb.content / "observations/batches" / f"{run}.json").is_file()


def test_both_sides_creating_the_same_page_refuses(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    new_page = "knowledge/new-shared-page.md"
    (kb.content / new_page).write_text(
        "---\ntitle: Shared page\n---\n# Shared page\n\nBatch text.\n", encoding="utf-8"
    )
    writer = _clone(kb, "writer")
    _push_from(
        writer,
        new_page,
        "---\ntitle: Shared page\n---\n# Shared page\n\nHand text.\n",
    )

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert new_page in refused.stderr
    assert "Change knowledge/new-shared-page.md" in refused.stderr
    assert (kb.content / "observations/batches" / f"{run}.json").is_file()


@pytest.mark.parametrize("operation", ["delete", "rename"])
def test_upstream_removal_of_a_page_linked_from_a_batch_page_refuses(
    remote_git_kb: Kb, operation: str
) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    source = kb.content / "knowledge/workflow.md"
    source.write_text(ARTICLE + "\nSee [NAS](infra/nas.md).\n", encoding="utf-8")
    writer = _clone(kb, "writer")
    if operation == "delete":
        run_git(writer, "rm", "--", "knowledge/infra/nas.md")
        message = "Remove linked NAS page"
        run_git(writer, "commit", "-q", "-m", message)
    else:
        run_git(writer, "mv", "knowledge/infra/nas.md", "knowledge/infra/nas-new.md")
        message = "Rename linked NAS page"
        run_git(writer, "commit", "-q", "-m", message)
    run_git(writer, "push", "-q", "origin", "main")

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "knowledge/infra/nas.md (linked from knowledge/workflow.md)" in refused.stderr
    assert message in refused.stderr
    assert (kb.content / "observations/batches" / f"{run}.json").is_file()


@pytest.mark.parametrize("operation", ["delete", "rename"])
def test_upstream_link_to_a_batch_removed_page_refuses(remote_git_kb: Kb, operation: str) -> None:
    kb = remote_git_kb
    run = _page_batch(kb, "knowledge/infra/nas.md")
    if operation == "delete":
        (kb.content / "knowledge/infra/nas.md").unlink()
    else:
        moved = kb("mv", "knowledge/infra/nas.md", "knowledge/infra/nas-new.md")
        assert moved.returncode == 0, moved.stderr
    writer = _clone(kb, "writer")
    link_text = ARTICLE + "\nSee [NAS](infra/nas.md).\n"
    (writer / "knowledge/workflow.md").write_text(link_text, encoding="utf-8")
    run_git(writer, "add", "--", "knowledge/workflow.md")
    run_git(writer, "commit", "-q", "-m", "Add link to removed NAS page")
    run_git(writer, "push", "-q", "origin", "main")

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "knowledge/infra/nas.md (linked from knowledge/workflow.md)" in refused.stderr
    assert "Add link to removed NAS page" in refused.stderr
    assert "-- knowledge/workflow.md" in refused.stderr


@pytest.mark.parametrize(
    "path",
    [
        "knowledge/infra/nas.md",
        "questions/resolved/remote-note.md",
        "observations/archived/remote-note.md",
        "sources/remote-note.md",
    ],
)
def test_upstream_changes_outside_the_batch_pages_rebase(remote_git_kb: Kb, path: str) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    writer = _clone(kb, "writer")
    _push_from(writer, path, "Upstream change outside the batch pages.\n")

    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert "Published: origin/main" in finished.stdout
    assert _origin_head(kb) == _head(kb)
    assert (
        run_git(kb.content, "show", f"HEAD:{path}") == "Upstream change outside the batch pages.\n"
    )


def test_no_push_defers_the_remote_overlap_check_until_publication(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _settled_batch(kb)
    writer = _clone(kb, "writer")
    _push_from(
        writer,
        "knowledge/workflow.md",
        ARTICLE + "\n## 3. Remote hand edit\n\nKeep this paragraph.\n",
    )

    local = kb("curate", "finish", run, "--no-push")

    assert local.returncode == 0, local.stderr
    committed = _head(kb)
    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "knowledge/workflow.md" in refused.stderr
    assert "Keep this paragraph." not in (kb.content / "knowledge/workflow.md").read_text(
        encoding="utf-8"
    )
    assert _head(kb) == committed


def test_failed_fetch_still_checks_local_same_page_commits(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    page = kb.content / "knowledge/workflow.md"
    run_git(kb.content, "checkout", "HEAD", "--", "knowledge/workflow.md")
    page.write_text(ARTICLE.replace("A durable", "A hand-edited"), encoding="utf-8")
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Hand edit workflow page")
    page.write_text(ARTICLE.replace("A durable", "A reconciled hand edit"), encoding="utf-8")
    run_git(kb.content, "remote", "set-url", "origin", str(kb.home / "missing-origin.git"))
    before = _head(kb)

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "knowledge/workflow.md" in refused.stderr
    assert "Hand edit workflow page" in refused.stderr
    assert _head(kb) == before


def test_failed_fetch_leaves_the_batch_committed_for_a_checked_retry(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    writer = _clone(kb, "writer")
    assert kb.origin is not None
    run_git(kb.content, "remote", "set-url", "origin", str(kb.home / "offline-origin.git"))

    deferred = kb("curate", "finish", run)

    assert deferred.returncode == 1
    assert "fetch origin/main failed" in deferred.stderr
    assert "Committed locally; not published" in deferred.stderr
    committed = _head(kb)
    _push_from(writer, "knowledge/workflow.md", ARTICLE + "\n## 3. Remote edit\n\nKeep it.\n")
    run_git(kb.content, "remote", "set-url", "origin", str(kb.origin))

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "knowledge/workflow.md" in refused.stderr
    assert "Change knowledge/workflow.md" in refused.stderr
    assert _head(kb) == committed

    origin_after_hand_edit = _origin_head(kb)
    synced = kb("sync")
    assert synced.returncode == 0, synced.stderr
    assert f"batch {run} is committed locally but unpublished" in synced.stdout
    assert f"run: kb curate finish {run}" in synced.stdout
    assert "Pulled:" not in synced.stdout
    assert "Pushed:" not in synced.stdout
    assert _head(kb) == committed
    assert _origin_head(kb) == origin_after_hand_edit

    before_manifests = len(list((kb.content / "observations/batches").glob("*.json")))
    started = kb("curate", "start", "--max-bytes", "1000000")
    assert started.returncode == 1
    assert "no batch created" in started.stderr
    assert f"run: kb curate finish {run}" in started.stderr
    assert _head(kb) == committed
    assert _origin_head(kb) == origin_after_hand_edit
    assert len(list((kb.content / "observations/batches").glob("*.json"))) == before_manifests


def test_a_missing_batch_base_refuses_instead_of_skipping_the_guard(git_kb: Kb) -> None:
    kb = git_kb
    run = _settled_batch(kb)
    manifest = kb.content / "observations/batches" / f"{run}.json"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            f'"base_commit": "{run_git(kb.content, "rev-parse", "HEAD").strip()}",',
            '"base_commit": null,',
        ),
        encoding="utf-8",
    )

    run_git(kb.content, "update-ref", "-d", f"refs/kb/curate/{run}/base")
    refused = kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert "batch has no base_commit" in refused.stderr
    head = run_git(kb.content, "rev-parse", "HEAD").strip()
    assert f"kb curate rebase {run} {head}" in refused.stderr
    assert manifest.is_file()


@pytest.mark.parametrize(
    "start_mode",
    ["pages", "no-sync", "sync", "stale", "observation-no-sync", "observation-sync"],
)
def test_start_refuses_while_a_previous_batch_commit_is_unpublished(
    remote_git_kb: Kb, start_mode: str
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    other = kb.content / "knowledge/other.md"
    other.write_text(
        "---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\n"
        "## Status\n\nCurrent as of 2020-01-01.\n"
    )
    request = kb.content / "observations/pending/request.md"
    request.parent.mkdir(parents=True, exist_ok=True)
    request.write_text(
        "---\ntitle: Request\ncreated: 2026-10-20\n---\n\nRequest.\n", encoding="utf-8"
    )
    run_git(kb.content, "add", "--", "knowledge/other.md", "observations/pending/request.md")
    run_git(kb.content, "commit", "-q", "-m", "Add other page")
    run_git(kb.content, "push", "-q", "origin", "main")
    run = _page_batch(kb, "knowledge/workflow.md")
    (kb.content / "knowledge/workflow.md").write_text(ARTICLE + "\nBatch one.\n", encoding="utf-8")
    local = kb("curate", "finish", run, "--no-push")
    assert local.returncode == 0, local.stderr
    writer = _clone(kb, "writer")
    _push_from(writer, "knowledge/workflow.md", ARTICLE + "\nHand edit.\n")
    refused = kb("curate", "finish", run)
    assert refused.returncode == 1

    before = len(list((kb.content / "observations/batches").glob("*.json")))
    if start_mode == "pages":
        started = kb("curate", "start", "--pages", "knowledge/other.md")
    elif start_mode == "no-sync":
        started = kb("curate", "start", "--no-sync", "--max-bytes", "1000000")
    elif start_mode == "stale":
        started = kb("curate", "start", "--stale", "1")
    elif start_mode == "observation-no-sync":
        started = kb("curate", "start", "--no-sync", "--observation", "request.md")
    elif start_mode == "observation-sync":
        started = kb("curate", "start", "--observation", "request.md")
    else:
        started = kb("curate", "start", "--max-bytes", "1000000")

    assert started.returncode == 1
    assert f"batch {run} is committed locally but unpublished" in started.stderr
    assert f"kb curate finish {run}" in started.stderr
    assert "skipping integration" not in started.stderr
    if start_mode in {"sync", "observation-sync"}:
        assert "refusing to start" in started.stderr
    assert len(list((kb.content / "observations/batches").glob("*.json"))) == before


def test_finish_refuses_a_second_batch_over_an_unpublished_batch(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    other = kb.content / "knowledge/other.md"
    other.write_text("---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\nOther page.\n")
    run_git(kb.content, "add", "--", "knowledge/other.md")
    run_git(kb.content, "commit", "-q", "-m", "Add other page")
    run_git(kb.content, "push", "-q", "origin", "main")
    first = _page_batch(kb, "knowledge/workflow.md")
    (kb.content / "knowledge/workflow.md").write_text(ARTICLE + "\nBatch one.\n", encoding="utf-8")
    committed = kb("curate", "finish", first, "--no-push")
    assert committed.returncode == 0, committed.stderr
    writer = _clone(kb, "writer")
    _push_from(writer, "knowledge/workflow.md", ARTICLE + "\nHand edit.\n")
    refused_first = kb("curate", "finish", first)
    assert refused_first.returncode == 1
    second = "20261027T120000-f00dcafe"
    second_manifest = json.loads(
        (kb.content / "observations/batches" / f"{first}.json").read_text(encoding="utf-8")
    )
    second_manifest["id"] = second
    second_manifest["pages"] = ["knowledge/other.md"]
    (kb.content / "observations/batches" / f"{second}.json").write_text(
        json.dumps(second_manifest, indent=2) + "\n", encoding="utf-8"
    )

    refused_second = kb("curate", "finish", second)

    assert refused_second.returncode == 1
    assert f"batch {first} is committed locally but unpublished" in refused_second.stderr
    assert f"kb curate finish {first}" in refused_second.stderr


@pytest.mark.parametrize(
    "start_args",
    [("--pages", "knowledge/other.md"), ("--no-sync", "--max-bytes", "1000000")],
    ids=["pages", "no-sync"],
)
def test_start_refuses_second_batch_without_an_origin_tracking_ref(
    remote_git_kb: Kb, start_args: tuple[str, ...]
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    other = kb.content / "knowledge/other.md"
    other.write_text("---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\nOther page.\n")
    run_git(kb.content, "add", "--", "knowledge/other.md")
    run_git(kb.content, "commit", "-q", "-m", "Add other page")
    run_git(kb.content, "push", "-q", "origin", "main")
    run_git(kb.content, "update-ref", "-d", "refs/remotes/origin/main")
    first = _page_batch(kb, "knowledge/workflow.md")
    (kb.content / "knowledge/workflow.md").write_text(ARTICLE + "\nBatch one.\n", encoding="utf-8")
    committed = kb("curate", "finish", first, "--no-push")
    assert committed.returncode == 0, committed.stderr

    started = kb("curate", "start", *start_args)

    assert started.returncode == 1
    assert f"batch {first} is committed locally but unpublished" in started.stderr


def test_an_older_batch_without_review_refs_still_finishes(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _page_batch(kb, "knowledge/workflow.md")
    run_git(kb.content, "update-ref", "-d", f"refs/kb/curate/{run}/base")
    page = kb.content / "knowledge/workflow.md"
    page.write_text(ARTICLE + "\nBatch edit.\n", encoding="utf-8")

    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert _origin_head(kb) == _head(kb)


def test_finish_preserves_a_nonoverlapping_upstream_edit_pulled_during_batch(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    page = "knowledge/workflow.md"
    run = _page_batch(kb, page)
    writer = _clone(kb, "writer")
    other_page = "knowledge/other.md"
    upstream = "---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\nUpstream text.\n"
    _push_from(writer, other_page, upstream)
    run_git(kb.content, "pull", "-q", "--ff-only", "origin", "main")
    edited = ARTICLE + "\nBatch edit.\n"
    (kb.content / page).write_text(edited, encoding="utf-8")

    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert _published_text(kb, page) == edited
    assert _published_text(kb, other_page) == upstream


@pytest.mark.parametrize("same_page", [False, True], ids=["other-page", "same-page"])
def test_hand_commit_on_top_of_committed_batch_rebases_without_amending(
    remote_git_kb: Kb, same_page: bool
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    other = kb.content / "knowledge/other.md"
    other.write_text("---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\nOther page.\n")
    run_git(kb.content, "add", "--", "knowledge/other.md")
    run_git(kb.content, "commit", "-q", "-m", "Add other page")
    run_git(kb.content, "push", "-q", "origin", "main")
    run = _page_batch(kb, "knowledge/workflow.md")
    page = kb.content / "knowledge/workflow.md"
    page.write_text(
        ARTICLE.replace("A durable workflow fact.", "A batch workflow fact."), encoding="utf-8"
    )
    local = kb("curate", "finish", run, "--no-push")
    assert local.returncode == 0, local.stderr
    hand_path = "knowledge/workflow.md" if same_page else "knowledge/other.md"
    hand_file = kb.content / hand_path
    hand_file.write_text(
        hand_file.read_text(encoding="utf-8") + "\nLocal hand line.\n", encoding="utf-8"
    )
    run_git(kb.content, "add", "--", hand_path)
    run_git(kb.content, "commit", "-q", "-m", "Local hand commit on top")
    writer = _clone(kb, "writer")
    remote_text = ARTICLE + "\n## 3. Remote\n\nRemote hand paragraph.\n"
    _push_from(writer, "knowledge/workflow.md", remote_text)

    refused = kb("curate", "finish", run)
    assert refused.returncode == 1
    reviewed_sha = _reviewed_sha(refused.stderr, run)
    rebased = kb("curate", "rebase", run, reviewed_sha)
    if rebased.returncode != 0:
        assert "git rebase --continue" in rebased.stderr
        reconciled = (
            ARTICLE.replace("A durable workflow fact.", "A batch workflow fact.")
            + "\n## 3. Remote\n\nRemote hand paragraph.\n\nLocal hand line.\n"
        )
        _resolve_rebase(kb, hand_path, reconciled)
    recorded = kb("curate", "rebase", run, reviewed_sha)
    assert recorded.returncode == 0, recorded.stderr

    assert "Local hand commit on top" in run_git(kb.content, "log", "--format=%s", "-5")
    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert kb.origin is not None
    published = run_git(kb.origin, "show", "refs/heads/main:knowledge/workflow.md")
    assert "Remote hand paragraph." in published
    if same_page:
        assert "Local hand line." in published


def test_committed_local_overlap_command_uses_parent_and_finishes(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    page = kb.content / "knowledge/workflow.md"
    hand_edit = ARTICLE.replace("A durable workflow fact.", "A hand-edited workflow fact.")
    page.write_text(hand_edit, encoding="utf-8")
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Hand edit before batch")
    parent = _head(kb)
    page.write_text(hand_edit + "\nBatch edit after review.\n", encoding="utf-8")
    run_git(kb.content, "add", "--all")
    run_git(kb.content, "commit", "-q", "-m", f"Curate {run}: synthetic batch")

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    reviewed_sha = _reviewed_sha(refused.stderr, run)
    assert reviewed_sha == parent
    rebase = kb("curate", "rebase", run, reviewed_sha)
    assert rebase.returncode == 0, rebase.stderr
    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    run_git(kb.content, "merge-base", "--is-ancestor", parent, "HEAD")


def test_harvest_commit_under_open_batch_survives_rebase_and_repeat(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    writer = _clone(kb, "writer")
    run = _page_batch(kb, "knowledge/workflow.md")
    (kb.content / "knowledge/workflow.md").write_text(
        ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, batch."),
        encoding="utf-8",
    )
    kb.config_file.parent.mkdir(parents=True, exist_ok=True)
    kb.config_file.write_text(
        f'content = "{kb.content.as_posix()}"\nharvest_since = 2026-10-24T00:00:00Z\n',
        encoding="utf-8",
    )
    source = FIXTURE_TRANSCRIPTS / "claude" / "projects" / "demo" / "main.jsonl"
    destination = kb.claude_config_dir / "projects" / "demo" / "main.jsonl"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    ready = datetime.fromisoformat("2026-10-25T00:00:00+00:00").timestamp()
    os.utime(destination, (ready, ready))

    synced = kb("sync")
    assert synced.returncode == 0, synced.stderr
    assert "Observe:" in run_git(kb.content, "log", "--format=%s", "-4")
    _push_from(
        writer,
        "knowledge/workflow.md",
        ARTICLE + "\n## 3. Remote\n\nRemote hand paragraph.\n",
    )
    refused = kb("curate", "finish", run)
    assert refused.returncode == 1
    reviewed_sha = _reviewed_sha(refused.stderr, run)

    rebased = kb("curate", "rebase", run, reviewed_sha)

    assert rebased.returncode == 0, rebased.stderr
    assert _batch_base(kb, run) == reviewed_sha
    repeated = kb("curate", "rebase", run, reviewed_sha)
    assert repeated.returncode == 0, repeated.stderr
    assert f"Batch base already recorded: {reviewed_sha}" in repeated.stdout
    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert "Observe:" in run_git(kb.content, "log", "--format=%s", "-5")
    assert _origin_head(kb) == _head(kb)


def test_committed_finish_refuses_dirty_files_when_autostash_is_enabled(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    other = kb.content / "knowledge/other.md"
    other.write_text("---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\nOther page.\n")
    run_git(kb.content, "add", "--", "knowledge/other.md")
    run_git(kb.content, "commit", "-q", "-m", "Add other page")
    run_git(kb.content, "push", "-q", "origin", "main")
    run = _page_batch(kb, "knowledge/workflow.md")
    (kb.content / "knowledge/workflow.md").write_text(ARTICLE + "\nBatch edit.\n", encoding="utf-8")
    committed = kb("curate", "finish", run, "--no-push")
    assert committed.returncode == 0, committed.stderr
    writer = _clone(kb, "writer")
    _push_from(
        writer,
        "knowledge/other.md",
        "---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\nRemote page.\n",
    )
    other.write_text(
        "---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\nLocal dirty page.\n",
        encoding="utf-8",
    )
    run_git(kb.content, "config", "rebase.autoStash", "true")
    before = _head(kb)

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "content repository has uncommitted changes: knowledge/other.md" in refused.stderr
    assert _head(kb) == before
    assert run_git(kb.content, "stash", "list") == ""
    assert _origin_head(kb) != before


@pytest.mark.parametrize("dirty_kind", ["untracked", "tracked-outside"])
def test_rebase_refuses_dirty_files_without_autostashing(
    remote_git_kb: Kb, dirty_kind: str
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _page_batch(kb, "knowledge/workflow.md")
    page = kb.content / "knowledge/workflow.md"
    page.write_text(ARTICLE + "\nBatch edit.\n", encoding="utf-8")
    committed = kb("curate", "finish", run, "--no-push")
    assert committed.returncode == 0, committed.stderr
    writer = _clone(kb, "writer")
    _push_from(writer, "knowledge/workflow.md", ARTICLE + "\n## 3. Remote\n\nRemote.\n")
    refused = kb("curate", "finish", run)
    assert refused.returncode == 1
    reviewed_sha = _reviewed_sha(refused.stderr, run)
    if dirty_kind == "untracked":
        dirty = kb.content / "scratch-notes.txt"
        dirty.write_text("Keep this note.\n", encoding="utf-8")
    else:
        dirty = next((kb.content / "observations/pending").glob("*.md"))
        dirty.write_text(dirty.read_text(encoding="utf-8") + "\nLocal change.\n", encoding="utf-8")
    run_git(kb.content, "config", "rebase.autoStash", "true")
    before = _head(kb)
    base_before = _batch_base(kb, run)

    rebased = kb("curate", "rebase", run, reviewed_sha)

    assert rebased.returncode == 1
    assert "content repository has uncommitted changes" in rebased.stderr
    assert _head(kb) == before
    assert _batch_base(kb, run) == base_before
    assert dirty.exists()
    assert run_git(kb.content, "stash", "list") == ""
    assert not (kb.content / ".git/rebase-merge").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-rebase hook is a POSIX script")
def test_pre_rebase_hook_failure_reports_that_no_rebase_started(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _page_batch(kb, "knowledge/workflow.md")
    (kb.content / "knowledge/workflow.md").write_text(ARTICLE + "\nBatch edit.\n", encoding="utf-8")
    committed = kb("curate", "finish", run, "--no-push")
    assert committed.returncode == 0, committed.stderr
    writer = _clone(kb, "writer")
    _push_from(writer, "knowledge/workflow.md", ARTICLE + "\n## 3. Remote\n\nRemote.\n")
    refused = kb("curate", "finish", run)
    assert refused.returncode == 1
    reviewed_sha = _reviewed_sha(refused.stderr, run)
    hook = kb.content / ".git/hooks/pre-rebase"
    hook.write_text("#!/bin/sh\necho 'pre-rebase: refused' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    before = _head(kb)
    base_before = _batch_base(kb, run)

    rebased = kb("curate", "rebase", run, reviewed_sha)

    assert rebased.returncode == 1
    assert "no rebase started" in rebased.stderr
    assert "pre-rebase: refused" in rebased.stderr
    assert _head(kb) == before
    assert _batch_base(kb, run) == base_before
    assert not (kb.content / ".git/rebase-merge").exists()


def test_a_local_overlap_is_checked_without_an_origin(git_kb: Kb) -> None:
    kb = git_kb
    run = _settled_batch(kb)
    page = kb.content / "knowledge/workflow.md"
    run_git(kb.content, "checkout", "HEAD", "--", "knowledge/workflow.md")
    page.write_text(ARTICLE.replace("A durable", "A hand-edited"), encoding="utf-8")
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Hand edit workflow page")
    page.write_text(ARTICLE.replace("A durable", "A reconciled hand edit"), encoding="utf-8")

    refused = kb("curate", "finish", run, "--no-push")

    assert refused.returncode == 1
    assert "knowledge/workflow.md" in refused.stderr
    assert "Hand edit workflow page" in refused.stderr


def _resolve_rebase(kb: Kb, path: str, content: str) -> None:
    (kb.content / path).write_text(content, encoding="utf-8")
    run_git(kb.content, "add", "--", path)
    run_git(kb.content, "-c", "core.editor=true", "rebase", "--continue")


def test_open_batch_review_rebase_and_finish_preserves_the_hand_edit(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _settled_batch(kb)
    run_git(kb.content, "push", "-q", "origin", "main")
    writer = _clone(kb, "writer")
    remote_text = (
        ARTICLE.replace("A durable workflow fact.", "A hand-edited workflow fact.")
        + "\n## 3. Remote hand edit\n\nKeep this paragraph.\n"
    )
    _push_from(writer, "knowledge/workflow.md", remote_text)

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    reviewed_sha = _reviewed_sha(refused.stderr, run)
    base = str(
        json.loads((kb.content / "observations/batches" / f"{run}.json").read_text())["base_commit"]
    )
    assert run_git(kb.content, "diff", f"{base}..{reviewed_sha}", "--", "knowledge/workflow.md")

    merged = (
        ARTICLE.replace("A durable workflow fact.", "A reconciled workflow fact, confirmed.")
        + "\n## 3. Remote hand edit\n\nKeep this paragraph.\n"
    )
    (kb.content / "knowledge/workflow.md").write_text(merged, encoding="utf-8")
    rebased = kb("curate", "rebase", run, reviewed_sha)

    assert rebased.returncode == 1
    assert "git rebase --continue" in rebased.stderr
    assert f"kb curate rebase {run} {reviewed_sha}" in rebased.stderr
    assert _batch_base(kb, run) == base
    conflict = (kb.content / "knowledge/workflow.md").read_text(encoding="utf-8")
    assert "<<<<<<<" in conflict, rebased.stderr

    stopped = kb("curate", "finish", run)

    assert stopped.returncode == 1
    assert "a rebase is in progress" in stopped.stderr
    assert "git rebase --continue" in stopped.stderr
    assert "git rebase --abort" in stopped.stderr
    _resolve_rebase(kb, "knowledge/workflow.md", merged)

    repeated = kb("curate", "rebase", run, reviewed_sha)
    assert repeated.returncode == 0, repeated.stderr
    assert f"Batch base: {reviewed_sha}" in repeated.stdout
    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert "Published: origin/main" in finished.stdout
    assert _batch_base(kb, run) is None
    assert _origin_head(kb) == _head(kb)
    assert kb.origin is not None
    published = run_git(kb.origin, "show", "refs/heads/main:knowledge/workflow.md")
    assert "A reconciled workflow fact, confirmed." in published
    assert "Keep this paragraph." in published


def test_committed_batch_review_rebase_and_finish_preserves_the_hand_edit(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _settled_batch(kb)
    run_git(kb.content, "push", "-q", "origin", "main")
    local = kb("curate", "finish", run, "--no-push")
    assert local.returncode == 0, local.stderr
    original_subject = run_git(kb.content, "log", "-1", "--format=%s").strip()
    writer = _clone(kb, "writer")
    remote_text = (
        ARTICLE.replace("A durable workflow fact.", "A hand-edited workflow fact.")
        + "\n## 3. Remote hand edit\n\nKeep this paragraph.\n"
    )
    _push_from(writer, "knowledge/workflow.md", remote_text)

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    reviewed_sha = _reviewed_sha(refused.stderr, run)
    rebased = kb("curate", "rebase", run, reviewed_sha)

    assert rebased.returncode == 1
    assert "git rebase --continue" in rebased.stderr
    assert f"kb curate rebase {run} {reviewed_sha}" in rebased.stderr
    merged = (
        ARTICLE.replace("A durable workflow fact.", "A reconciled workflow fact, confirmed.")
        + "\n## 3. Remote hand edit\n\nKeep this paragraph.\n"
    )
    _resolve_rebase(kb, "knowledge/workflow.md", merged)

    assert run_git(kb.content, "log", "-1", "--format=%s").strip() == original_subject
    assert run_git(kb.content, "rev-parse", "HEAD^").strip() == reviewed_sha
    repeated = kb("curate", "rebase", run, reviewed_sha)
    assert repeated.returncode == 0, repeated.stderr
    assert f"Batch base: {reviewed_sha}" in repeated.stdout
    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert "Published: origin/main" in finished.stdout
    assert _origin_head(kb) == _head(kb)
    assert kb.origin is not None
    published = run_git(kb.origin, "show", "refs/heads/main:knowledge/workflow.md")
    assert "A reconciled workflow fact, confirmed." in published
    assert "Keep this paragraph." in published


def test_abandon_clears_refs_after_git_skips_the_batch_commit(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _page_batch(kb, "knowledge/workflow.md")
    page = kb.content / "knowledge/workflow.md"
    page.write_text(ARTICLE.replace("A durable workflow fact.", "Curated resolution."))
    writer = _clone(kb, "writer")
    _push_from(
        writer,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "A hand-edited workflow fact."),
    )

    refused = kb("curate", "finish", run)
    assert refused.returncode == 1
    reviewed_sha = _reviewed_sha(refused.stderr, run)
    rebased = kb("curate", "rebase", run, reviewed_sha)
    assert rebased.returncode == 1
    assert "git rebase --continue" in rebased.stderr

    run_git(kb.content, "rebase", "--skip")
    assert not (kb.content / "observations/batches" / f"{run}.json").exists()
    assert _batch_base(kb, run) is not None

    abandoned = kb("curate", "abandon", run)

    assert abandoned.returncode == 0, abandoned.stderr
    assert (
        f"Cleared refs for batch {run}; no commit, stash, or worktree holds it." in abandoned.stdout
    )
    assert _batch_base(kb, run) is None


def test_abandon_ignores_a_base_ref_that_holds_the_batch_commit(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _page_batch(kb, "knowledge/workflow.md")
    page = kb.content / "knowledge/workflow.md"
    page.write_text(ARTICLE.replace("A durable workflow fact.", "Curated resolution."))

    committed = kb("curate", "finish", run, "--no-push")

    assert committed.returncode == 0, committed.stderr
    batch_commit = _head(kb)
    run_git(kb.content, "commit", "--allow-empty", "-q", "-m", "Hold the batch commit")
    holder = _head(kb)
    run_git(kb.content, "update-ref", f"refs/kb/curate/{run}/base", holder)
    run_git(kb.content, "reset", "--hard", "origin/main")
    containing_refs = run_git(
        kb.content,
        "for-each-ref",
        "--contains",
        batch_commit,
        "--format=%(refname)",
    )
    assert containing_refs.splitlines() == [f"refs/kb/curate/{run}/base"]

    abandoned = kb("curate", "abandon", run)

    assert abandoned.returncode == 0, abandoned.stderr
    assert (
        f"Cleared refs for batch {run}; no commit, stash, or worktree holds it." in abandoned.stdout
    )
    assert _batch_base(kb, run) is None


def test_add_add_conflict_uses_the_reviewed_rebase_path(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    run = _page_batch(kb, "knowledge/workflow.md")
    new_page = kb.content / "knowledge/shared.md"
    new_page.write_text(
        "---\ntitle: Shared\nupdated: 2026-10-20\n---\n# Shared\n\nBatch version.\n",
        encoding="utf-8",
    )
    writer = _clone(kb, "writer")
    _push_from(
        writer,
        "knowledge/shared.md",
        "---\ntitle: Shared\nupdated: 2026-10-20\n---\n# Shared\n\nHand version.\n",
    )

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    reviewed_sha = _reviewed_sha(refused.stderr, run)
    assert "knowledge/shared.md" in refused.stderr
    rebased = kb("curate", "rebase", run, reviewed_sha)

    assert rebased.returncode == 1, rebased.stderr
    conflict = new_page.read_text(encoding="utf-8")
    assert "<<<<<<<" in conflict, rebased.stderr
    _resolve_rebase(
        kb,
        "knowledge/shared.md",
        "---\ntitle: Shared\nupdated: 2026-10-20\n---\n# Shared\n\nHand version kept. Batch details reviewed.\n",
    )
    recorded = kb("curate", "rebase", run, reviewed_sha)
    assert recorded.returncode == 0, recorded.stderr
    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert "Published: origin/main" in finished.stdout
    assert kb.origin is not None
    assert "Hand version kept." in run_git(kb.origin, "show", "refs/heads/main:knowledge/shared.md")


def test_local_overlap_reconciles_worktree_then_rebases_onto_head(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    page = kb.content / "knowledge/workflow.md"
    run_git(kb.content, "checkout", "HEAD", "--", "knowledge/workflow.md")
    hand_edit = ARTICLE.replace("A durable workflow fact.", "A hand-edited workflow fact.")
    page.write_text(hand_edit, encoding="utf-8")
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Hand edit workflow page")
    reviewed_sha = _head(kb)
    merged = hand_edit.replace(
        "A hand-edited workflow fact.", "A reconciled hand edit, batch fact confirmed."
    )
    page.write_text(merged, encoding="utf-8")

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert f"local HEAD: {reviewed_sha}" in refused.stderr
    rebased = kb("curate", "rebase", run, reviewed_sha)

    assert rebased.returncode == 0, rebased.stderr
    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert kb.origin is not None
    assert "A reconciled hand edit, batch fact confirmed." in run_git(
        kb.origin, "show", "refs/heads/main:knowledge/workflow.md"
    )


@pytest.mark.parametrize("case", ["legacy-two", "single-after"])
def test_legacy_batch_ranges_finish_after_later_local_commits(remote_git_kb: Kb, case: str) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    first_page = "knowledge/workflow.md"
    second_page = "knowledge/second.md"
    second_text = "---\ntitle: Second\nupdated: 2026-10-20\n---\n# Second\n\nSecond text.\n"
    (kb.content / second_page).write_text(second_text, encoding="utf-8")
    run_git(kb.content, "add", "--", second_page)
    run_git(kb.content, "commit", "-qm", "Add second page")
    run_git(kb.content, "push", "-q", "origin", "main")
    if case == "single-after":
        run = _page_batch(kb, first_page)
        (kb.content / first_page).write_text(
            ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, BATCH."),
            encoding="utf-8",
        )
        committed = kb("curate", "finish", run, "--no-push")
        assert committed.returncode == 0, committed.stderr
        hand_text = _published_text(kb, second_page).replace(
            "Second text.", "Second text, LOCAL HAND."
        )
        (kb.content / second_page).write_text(hand_text, encoding="utf-8")
        run_git(kb.content, "add", second_page)
        run_git(kb.content, "commit", "-q", "-m", "Local hand after batch")
        reviewed = _head(kb)
        rebased = kb("curate", "rebase", run, reviewed)
        assert rebased.returncode == 0, rebased.stderr
        finished = kb("curate", "finish", run)
        assert finished.returncode == 0, finished.stderr
        assert "BATCH" in _published_text(kb, first_page)
        assert "LOCAL HAND" in _published_text(kb, second_page)
        return

    first = _page_batch(kb, first_page)
    (kb.content / first_page).write_text(
        ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, BATCH ONE."),
        encoding="utf-8",
    )
    committed = kb("curate", "finish", first, "--no-push")
    assert committed.returncode == 0, committed.stderr
    run_git(kb.content, "update-ref", "-d", f"refs/kb/curate/{first}/base")
    run_git(kb.content, "update-ref", "-d", "refs/remotes/origin/main")

    second = _page_batch(kb, second_page)
    run_git(kb.content, "stash", "push", "-q", "-u")
    second_text = (kb.content / second_page).read_text(encoding="utf-8")
    hand_text = second_text.replace("Second text.", "Second text, LOCAL HAND H2.")
    (kb.content / second_page).write_text(hand_text, encoding="utf-8")
    run_git(kb.content, "add", second_page)
    run_git(kb.content, "commit", "-q", "-m", "Hand H2 after batch start")
    run_git(kb.content, "stash", "pop", "-q")
    (kb.content / second_page).write_text(
        hand_text.replace("# Second", "# Second BATCH TWO"), encoding="utf-8"
    )
    second_finish = kb("curate", "finish", second, "--no-push")
    if second_finish.returncode != 0:
        reviewed = _reviewed_sha(second_finish.stderr, second)
        rebase = kb("curate", "rebase", second, reviewed)
        assert rebase.returncode == 0, rebase.stderr
    for _ in range(4):
        first_finish = kb("curate", "finish", first)
        if first_finish.returncode == 0:
            break
        reviews = {
            match.group(1): match.group(2) for match in REVIEW_RE.finditer(first_finish.stderr)
        }
        if first in reviews:
            rebase_run, reviewed = first, reviews[first]
        elif second in reviews:
            rebase_run, reviewed = second, reviews[second]
        else:
            manifest_commit = run_git(
                kb.content,
                "log",
                "--diff-filter=A",
                "--format=%H",
                "--",
                f"observations/batches/{first}.json",
            ).split()[0]
            reviewed = run_git(kb.content, "rev-parse", f"{manifest_commit}^").strip()
            rebase_run = first
        rebased = kb("curate", "rebase", rebase_run, reviewed)
        assert rebased.returncode == 0, rebased.stderr
    else:
        pytest.fail("legacy batches did not publish after four reviewed rebases")

    assert "BATCH ONE" in _published_text(kb, first_page)
    assert "BATCH TWO" in _published_text(kb, second_page)
    assert "LOCAL HAND H2" in _published_text(kb, second_page)


def test_later_local_commit_on_top_of_batch_does_not_block_publication(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    local = kb("curate", "finish", run, "--no-push")
    assert local.returncode == 0, local.stderr
    page = kb.content / "knowledge/workflow.md"
    with page.open("a", encoding="utf-8") as article:
        article.write("\nLater hand commit.\n")
    run_git(kb.content, "add", "--", "knowledge/workflow.md")
    run_git(kb.content, "commit", "-q", "-m", "Hand edit after batch")

    finished = kb("curate", "finish", run)

    assert finished.returncode == 0, finished.stderr
    assert "Published: origin/main" in finished.stdout
    assert kb.origin is not None
    assert "Later hand commit." in run_git(
        kb.origin, "show", "refs/heads/main:knowledge/workflow.md"
    )


def test_finish_rebases_onto_the_checked_sha_if_tracking_ref_moves(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    writer = _clone(kb, "writer")
    _push_from(writer, "knowledge/infra/backups.md", "# Backups\n\nFirst remote edit.\n")
    first_sha = run_git(writer, "rev-parse", "HEAD").strip()
    (writer / "knowledge/infra/nas.md").write_text(
        "# NAS\n\nSecond remote edit.\n", encoding="utf-8"
    )
    run_git(writer, "add", "--", "knowledge/infra/nas.md")
    run_git(writer, "commit", "-q", "-m", "Move origin after review")
    hook = kb.content / ".git/hooks/pre-rebase"
    target_file = kb.home / "rebase-target.txt"
    hook.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$1\" > {shlex.quote(str(target_file))}\n"
        f"git -C {shlex.quote(str(writer))} push -q origin main\n"
        f"rm -f {shlex.quote(str(hook))}\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)

    raced = kb("curate", "finish", run)

    assert raced.returncode == 1
    assert target_file.read_text(encoding="utf-8").strip() == first_sha
    assert "push origin/main failed" in raced.stderr
    assert f"kb curate finish {run}" in raced.stderr
    assert _origin_head(kb) != _head(kb)
    committed = COMMIT_RE.search(raced.stdout)
    assert committed is not None, raced.stdout
    assert _head(kb) == committed.group(1)

    retry = kb("curate", "finish", run)

    assert retry.returncode == 0, retry.stderr
    assert "Published: origin/main" in retry.stdout
    assert _origin_head(kb) == _head(kb)


def test_second_upstream_overlap_after_refusal_requires_review_of_new_sha(
    remote_git_kb: Kb,
) -> None:
    kb = remote_git_kb
    run = _settled_batch(kb)
    writer = _clone(kb, "writer")
    _push_from(writer, "knowledge/workflow.md", ARTICLE + "\n## 3 First edit\n\nFirst.\n")
    first_refusal = kb("curate", "finish", run)
    assert first_refusal.returncode == 1
    old_sha = _reviewed_sha(first_refusal.stderr, run)
    (writer / "knowledge/workflow.md").write_text(
        ARTICLE + "\n## 3 Second edit\n\nSecond.\n", encoding="utf-8"
    )
    run_git(writer, "add", "--", "knowledge/workflow.md")
    run_git(writer, "commit", "-q", "-m", "Second upstream hand edit")
    run_git(writer, "push", "-q", "origin", "main")

    refused = kb("curate", "rebase", run, old_sha)

    assert refused.returncode == 1
    new_sha = _reviewed_sha(refused.stderr, run)
    assert new_sha != old_sha
    assert "Second upstream hand edit" in refused.stderr


def test_reviewed_rebase_refuses_an_older_sha_for_committed_batch(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _seed_workflow_page(kb)
    base = _head(kb)
    writer = _clone(kb, "writer")
    run = _page_batch(kb, "knowledge/workflow.md")
    (kb.content / "knowledge/workflow.md").write_text(
        ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, BATCH."),
        encoding="utf-8",
    )
    committed = kb("curate", "finish", run, "--no-push")
    assert committed.returncode == 0, committed.stderr
    _push_from(
        writer,
        "knowledge/workflow.md",
        ARTICLE.replace("A repeated durable fact.", "A repeated durable fact, UPSTREAM."),
    )
    refusal = kb("curate", "finish", run)
    assert refusal.returncode == 1
    overlap = kb("curate", "rebase", run, base)
    assert overlap.returncode == 1
    assert "overlap" in overlap.stderr.lower()
    still_refused = kb("curate", "finish", run)
    assert still_refused.returncode == 1
    assert "BATCH" not in _published_text(kb, "knowledge/workflow.md")
    assert "UPSTREAM" in _published_text(kb, "knowledge/workflow.md")


def test_rebase_requires_a_reviewed_sha(remote_git_kb: Kb) -> None:
    run = _settled_batch(remote_git_kb)

    missing = remote_git_kb("curate", "rebase", run)
    malformed = remote_git_kb("curate", "rebase", run, "HEAD")

    assert missing.returncode == 1
    assert missing.stderr == "Usage: kb curate rebase RUN SHA\n"
    assert malformed.returncode == 1
    assert malformed.stderr == "Usage: kb curate rebase RUN SHA\n"
