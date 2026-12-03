"""End-to-end regressions for curation batches across upstream rewrites."""

import re
import subprocess
from pathlib import Path

import pytest

from .harness import Kb, make_linked_worktree_kb, make_remote_git_kb, make_subdirectory_kb, run_git

ARTICLE = (
    "---\ntitle: Workflow evidence\nupdated: 2026-10-20\n---\n"
    "# Workflow evidence\n\n## 1. Incorporated fact\n\nA durable workflow fact.\n\n"
    "## 2. Duplicate fact\n\nA repeated durable fact.\n"
)
OTHER = "---\ntitle: Other\nupdated: 2026-10-20\n---\n# Other\n\nOther text.\n"
THIRD = "---\ntitle: Third\nupdated: 2026-10-20\n---\n# Third\n\nT.\n"
RUN_RE = re.compile(r"Created batch: ([0-9]{8}T[0-9]{6}-[0-9a-f]{8})\n")
REVIEW_RE = re.compile(r"kb curate rebase ([0-9]{8}T[0-9]{6}-[0-9a-f]{8}) ([0-9a-f]{40})")


def _remote_kb(tmp_path: Path) -> Kb:
    kb = make_remote_git_kb(tmp_path)
    _write(kb.content, "knowledge/workflow.md", ARTICLE)
    _write(kb.content, "knowledge/other.md", OTHER)
    _write(kb.content, "knowledge/second.md", OTHER.replace("Other", "Second"))
    _write(kb.content, "knowledge/third.md", THIRD)
    run_git(kb.content, "add", "--all")
    run_git(kb.content, "commit", "-q", "-m", "Seed rewrite guard pages")
    run_git(kb.content, "push", "-q", "origin", "main")
    return kb


def _write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _head(kb: Kb) -> str:
    return run_git(kb.content, "rev-parse", "HEAD").strip()


def _clone(kb: Kb, name: str = "writer") -> Path:
    assert kb.origin is not None
    destination = kb.home / name
    run_git(kb.home, "clone", "-q", str(kb.origin), str(destination))
    return destination


def _push(writer: Path, relative: str, text: str, message: str) -> str:
    run_git(writer, "pull", "-q", "--rebase", "origin", "main")
    _write(writer, relative, text)
    run_git(writer, "add", "--", relative)
    run_git(writer, "commit", "-q", "-m", message)
    run_git(writer, "push", "-q", "origin", "main")
    return run_git(writer, "rev-parse", "HEAD").strip()


def _rewrite(writer: Path, base: str, relative: str, text: str, message: str = "Rewrite") -> str:
    run_git(writer, "reset", "-q", "--hard", base)
    _write(writer, relative, text)
    run_git(writer, "add", "--", relative)
    run_git(writer, "commit", "-q", "-m", message)
    run_git(writer, "push", "-q", "--force", "origin", "main")
    return run_git(writer, "rev-parse", "HEAD").strip()


def _start_batch(kb: Kb, *pages: str) -> str:
    started = kb("curate", "start", "--pages", *pages)
    assert started.returncode == 0, started.stderr
    match = RUN_RE.search(started.stdout)
    assert match is not None, started.stdout
    return match.group(1)


def _reviewed_sha(stderr: str, run: str) -> str:
    reviewed = [match.group(2) for match in REVIEW_RE.finditer(stderr) if match.group(1) == run]
    assert reviewed, stderr
    return reviewed[0]


def _ref(kb: Kb, run: str, name: str) -> str | None:
    value = run_git(
        kb.content,
        "for-each-ref",
        "--format=%(objectname)",
        f"refs/kb/curate/{run}/{name}",
    ).strip()
    return value or None


def _delete_refs(kb: Kb, run: str) -> None:
    for name in ("base", "upstream"):
        run_git(kb.content, "update-ref", "-d", f"refs/kb/curate/{run}/{name}")


def _assert_no_ref_recovery_message(stderr: str, run: str, reviewed: str, parent: str) -> None:
    keep = f"If it shows only your own unpushed commits, keep them with: kb curate rebase {run} {parent}"
    drop = (
        f"If it shows commits that origin dropped in a rewrite, run: git rebase --onto "
        f"{reviewed} {parent}, then run: kb curate rebase {run} {reviewed}"
    )

    assert f"git log --oneline {reviewed}..{parent}" in stderr
    assert keep in stderr
    assert drop in stderr
    assert stderr.index(keep) < stderr.index(drop)


def _origin_log(kb: Kb) -> str:
    assert kb.origin is not None
    return run_git(kb.origin, "log", "--format=%s", "refs/heads/main")


def _origin_text(kb: Kb, relative: str) -> str:
    assert kb.origin is not None
    return run_git(kb.origin, "show", f"refs/heads/main:{relative}")


def _assert_dropped_commit_absent(kb: Kb, relative: str | None = None) -> None:
    assert "Upstream mistake D" not in _origin_log(kb)
    if relative is not None:
        assert "MISTAKE X" not in _origin_text(kb, relative)


def _dropped_batch(
    tmp_path: Path, *, committed: bool = True
) -> tuple[Kb, Path, str, str, str, str]:
    kb = _remote_kb(tmp_path)
    base = _head(kb)
    writer = _clone(kb)
    _push(
        writer,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "Mistaken hand edit D.")
        + "\n## 3. Mistake\n\nMISTAKE X.\n",
        "Upstream mistake D",
    )
    synced = kb("sync")
    assert synced.returncode == 0, synced.stderr
    run = _start_batch(kb, "knowledge/workflow.md")
    _write(
        kb.content,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "Curated resolution.")
        + "\n## 3. Mistake\n\nMISTAKE X.\n",
    )
    if committed:
        finished = kb("curate", "finish", run, "--no-push")
        assert finished.returncode == 0, finished.stderr
    reviewed = _rewrite(
        writer,
        base,
        "knowledge/third.md",
        THIRD + "\nRewrite Y drops D.\n",
        "Rewrite drops D",
    )
    refusal = kb("curate", "finish", run)
    assert refusal.returncode == 1
    assert f"kb curate rebase {run} {reviewed}" in refusal.stderr
    return kb, writer, run, base, reviewed, refusal.stderr


def _finish_reviewed(kb: Kb, run: str, reviewed: str) -> None:
    rebased = kb("curate", "rebase", run, reviewed)
    assert rebased.returncode == 0, rebased.stderr
    finished = kb("curate", "finish", run)
    assert finished.returncode == 0, finished.stderr


@pytest.mark.parametrize(
    "integration",
    [
        "pull",
        "fetch-rebase",
        "sync",
        "pull-before-start",
        "pull-no-rewrite",
        "fetch-merge",
        "plain-rebase",
        "pre-fetch-only",
        "no-reflog",
    ],
)
def test_publish_preserves_origin_after_integrating_a_newer_tip(
    tmp_path: Path, integration: str
) -> None:
    kb = _remote_kb(tmp_path)
    base = _head(kb)
    writer = _clone(kb)
    page = "knowledge/workflow.md"
    if integration != "pull-before-start":
        run = _start_batch(kb, page)
    upstream_edit = OTHER + "\nMISTAKE X.\n"
    _push(writer, "knowledge/other.md", upstream_edit, "Upstream mistake D")
    if integration == "sync":
        # Sync requires a clean worktree, including the untracked batch manifest.
        run_git(kb.content, "stash", "push", "-q", "-u")
        synced = kb("sync")
        assert synced.returncode == 0, synced.stderr
        assert "Pulled: 1 commit(s)" in synced.stdout
        run_git(kb.content, "stash", "pop", "-q")
    elif integration == "fetch-merge":
        run_git(kb.content, "fetch", "-q", "origin")
        run_git(kb.content, "merge", "--ff-only", "origin/main")
    else:
        run_git(kb.content, "pull", "-q", "--ff-only", "origin", "main")
    if integration == "pull-before-start":
        run = _start_batch(kb, page)
    assert (kb.content / "knowledge/other.md").read_text(encoding="utf-8") == upstream_edit
    curated = ARTICLE.replace("A durable workflow fact.", "Curated resolution.")
    _write(kb.content, page, curated)

    if integration == "pull-no-rewrite":
        finished = kb("curate", "finish", run)
        assert finished.returncode == 0, finished.stderr
        assert _origin_text(kb, page) == curated
        assert _origin_text(kb, "knowledge/other.md") == upstream_edit
        return

    if integration in {"plain-rebase", "no-reflog"}:
        committed = kb("curate", "finish", run, "--no-push")
        assert committed.returncode == 0, committed.stderr
    rewritten_text = THIRD + "\nRewrite Y drops D.\n"
    reviewed = _rewrite(writer, base, "knowledge/third.md", rewritten_text)
    if integration in {"fetch-rebase", "plain-rebase", "no-reflog"}:
        run_git(kb.content, "fetch", "-q", "origin")
    if integration == "plain-rebase":
        run_git(kb.content, "rebase", "--onto", "origin/main", base)
        assert (kb.content / "knowledge/other.md").read_text(encoding="utf-8") == upstream_edit
    if integration in {"pre-fetch-only", "no-reflog"}:
        run_git(kb.content, "config", "core.logAllRefUpdates", "false")
        run_git(kb.content, "reflog", "expire", "--expire=now", "--all")

    if integration != "fetch-rebase":
        refused = kb("curate", "finish", run)
        assert refused.returncode == 1
        if integration == "plain-rebase":
            replay = run_git(kb.content, "rev-parse", "HEAD^").strip()
            assert f"outgoing commit {replay} replays commit" in refused.stderr
            run_git(kb.content, "rebase", "--onto", reviewed, replay)
        else:
            assert f"kb curate rebase {run} {reviewed}" in refused.stderr
        assert _origin_text(kb, page) == ARTICLE
        assert _origin_text(kb, "knowledge/other.md") == OTHER

    if integration == "no-reflog":
        refused = kb("curate", "rebase", run, reviewed)
        assert refused.returncode == 1
        parent = run_git(kb.content, "rev-parse", "HEAD^").strip()
        _assert_no_ref_recovery_message(refused.stderr, run, reviewed, parent)
        run_git(kb.content, "rebase", "--onto", reviewed, parent)
    _finish_reviewed(kb, run, reviewed)
    _assert_dropped_commit_absent(kb, "knowledge/other.md")
    assert _origin_text(kb, page) == curated
    assert _origin_text(kb, "knowledge/other.md") == OTHER
    assert _origin_text(kb, "knowledge/third.md") == rewritten_text


@pytest.mark.parametrize(
    ("integration", "command"),
    [
        ("hand-rebase", "finish"),
        ("hand-rebase", "rebase"),
        ("cherry-pick", "finish"),
        ("no-reflog", "finish"),
        ("no-reflog", "rebase"),
        ("local-commit", "finish"),
    ],
)
def test_guard_compares_author_and_subject_when_patch_context_changes(
    tmp_path: Path, integration: str, command: str
) -> None:
    kb = _remote_kb(tmp_path)
    page = "knowledge/workflow.md"
    other = "knowledge/other.md"
    original = OTHER + "Line two.\nLine three.\nLine four.\nLine five.\n"
    _write(kb.content, other, original)
    run_git(kb.content, "add", "--", other)
    run_git(kb.content, "commit", "-qm", "Prepare patch context")
    run_git(kb.content, "push", "-q", "origin", "main")
    base = _head(kb)
    writer = _clone(kb)
    run = _start_batch(kb, page)
    subject = "Upstream mistake D"
    dropped = _push(writer, other, original.replace("Other text.", "MISTAKE X."), subject)
    run_git(kb.content, "pull", "-q", "--ff-only", "origin", "main")
    curated = ARTICLE.replace("A durable workflow fact.", "Curated resolution.")
    _write(kb.content, page, curated)
    committed = kb("curate", "finish", run, "--no-push")
    assert committed.returncode == 0, committed.stderr
    batch_commit = _head(kb)
    rewrite_line = "Line five." if integration == "local-commit" else "Line four."
    rewritten = original.replace(rewrite_line, "Rewrite Y.")
    reviewed = _rewrite(writer, base, other, rewritten)
    if integration == "no-reflog":
        run_git(kb.content, "config", "core.logAllRefUpdates", "false")
        run_git(kb.content, "reflog", "expire", "--expire=now", "--all")
        assert _ref(kb, run, "upstream") == base
    run_git(kb.content, "fetch", "-q", "origin")
    if integration in {"cherry-pick", "local-commit"}:
        run_git(kb.content, "reset", "--hard", "origin/main")
        if integration == "cherry-pick":
            run_git(kb.content, "cherry-pick", dropped)
        else:
            _write(kb.content, other, rewritten.replace("Other text.", "MISTAKE X."))
            run_git(kb.content, "add", "--", other)
            run_git(kb.content, "commit", "-qm", subject, "--date=2001-01-01T00:00:00Z")
            author = "%an <%ae> %s"
            assert kb.git("show", "-s", f"--format={author}", "HEAD") == kb.git(
                "show", "-s", f"--format={author}", dropped
            )
        run_git(kb.content, "cherry-pick", batch_commit)
    else:
        run_git(kb.content, "rebase", "--no-fork-point", "origin/main")
    replay = kb.git("rev-parse", "HEAD^").strip()
    assert replay != dropped
    cherry_marker = "-" if integration == "local-commit" else "+"
    assert kb.git("cherry", "HEAD", dropped).strip() == f"{cherry_marker} {dropped}"

    if integration == "local-commit":
        finished = kb("curate", "finish", run)
        assert finished.returncode == 0, finished.stderr
        assert _origin_text(kb, other) == rewritten.replace("Other text.", "MISTAKE X.")
        assert _origin_text(kb, page) == curated
        return

    words = ("rebase", run, reviewed) if command == "rebase" else ("finish", run)
    refused = kb("curate", *words)
    assert refused.returncode == 1, refused.stderr
    if integration == "no-reflog":
        _assert_no_ref_recovery_message(refused.stderr, run, reviewed, replay)
    else:
        assert f"outgoing commit {replay} replays commit {dropped}" in refused.stderr
        assert f"git rebase -i {replay}^" in refused.stderr
        if command == "rebase":
            finished = kb("curate", "finish", run)
            assert finished.returncode == 1, finished.stderr
            assert f"outgoing commit {replay} replays commit {dropped}" in finished.stderr
    assert kb.git("rev-parse", "HEAD^").strip() == replay
    assert _origin_text(kb, other) == rewritten
    assert _origin_text(kb, page) == ARTICLE

    run_git(kb.content, "rebase", "--onto", reviewed, replay)
    _finish_reviewed(kb, run, reviewed)
    assert _origin_text(kb, other) == rewritten
    assert _origin_text(kb, page) == curated


def _drop_replayed_commit_and_finish(kb: Kb, run: str, reviewed: str) -> None:
    replay = run_git(kb.content, "rev-parse", "HEAD^").strip()
    refused = kb("curate", "rebase", run, reviewed)
    assert refused.returncode == 1
    assert f"outgoing commit {replay} replays commit" in refused.stderr
    with pytest.raises(subprocess.CalledProcessError, match="exit status 1"):
        run_git(kb.content, "rebase", "--onto", reviewed, replay)
    _continue_conflicted_batch(kb)
    _finish_reviewed(kb, run, reviewed)


@pytest.mark.parametrize("state", ["committed", "open"])
def test_plain_rebase_requires_manually_dropping_replayed_commit(
    tmp_path: Path, state: str
) -> None:
    kb, _, run, _, reviewed, _ = _dropped_batch(tmp_path, committed=state == "committed")
    if state == "open":
        committed = kb("curate", "finish", run, "--no-push")
        assert committed.returncode == 0, committed.stderr

    run_git(kb.content, "fetch", "-q", "origin")
    run_git(kb.content, "rebase", "origin/main")
    _drop_replayed_commit_and_finish(kb, run, reviewed)

    _assert_dropped_commit_absent(kb, "knowledge/workflow.md")
    assert "Curated resolution." in _origin_text(kb, "knowledge/workflow.md")


def test_aborted_review_rebase_then_plain_rebase_still_refuses_replayed_commit(
    tmp_path: Path,
) -> None:
    kb, _, run, _, reviewed, _ = _dropped_batch(tmp_path)

    stopped = kb("curate", "rebase", run, reviewed)
    assert stopped.returncode == 1
    assert "stopped" in stopped.stderr
    finish_while_stopped = kb("curate", "finish", run)
    assert finish_while_stopped.returncode == 1
    assert "a rebase is in progress" in finish_while_stopped.stderr
    assert "batch not found" not in finish_while_stopped.stderr
    run_git(kb.content, "rebase", "--abort")
    run_git(kb.content, "fetch", "-q", "origin")
    run_git(kb.content, "rebase", "origin/main")
    _drop_replayed_commit_and_finish(kb, run, reviewed)

    _assert_dropped_commit_absent(kb, "knowledge/workflow.md")


def test_batch_without_own_upstream_ref_borrows_earlier_batch_ref(
    tmp_path: Path,
) -> None:
    kb = _remote_kb(tmp_path)
    base = _head(kb)
    writer = _clone(kb)
    _push(
        writer,
        "knowledge/third.md",
        THIRD + "\nMISTAKE X.\n",
        "Upstream mistake D",
    )
    synced = kb("sync")
    assert synced.returncode == 0, synced.stderr

    first = _start_batch(kb, "knowledge/workflow.md")
    _write(
        kb.content,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, BATCH A."),
    )
    first_finish = kb("curate", "finish", first, "--no-push")
    assert first_finish.returncode == 0, first_finish.stderr
    first_upstream = _ref(kb, first, "upstream")
    assert first_upstream is not None

    first_commit = _head(kb)
    run_git(kb.content, "update-ref", "refs/test/rewrite-guard/first", first_commit)
    run_git(kb.content, "reset", "--hard", f"{first_commit}^")
    run_git(kb.content, "update-ref", "-d", "refs/remotes/origin/main")
    second = _start_batch(kb, "knowledge/second.md")
    _write(
        kb.content,
        "knowledge/second.md",
        OTHER.replace("Other", "Second").replace("Second text.", "Second text, BATCH B."),
    )
    second_finish = kb("curate", "finish", second, "--no-push")
    assert second_finish.returncode == 0, second_finish.stderr
    assert _ref(kb, second, "upstream") is None
    second_commit = _head(kb)
    run_git(kb.content, "update-ref", "refs/test/rewrite-guard/second", second_commit)
    run_git(kb.content, "reset", "--hard", first_commit)
    run_git(kb.content, "cherry-pick", second_commit)
    run_git(kb.content, "update-ref", "-d", "refs/test/rewrite-guard/first")
    run_git(kb.content, "update-ref", "-d", "refs/test/rewrite-guard/second")

    _push(
        writer,
        "knowledge/workflow.md",
        ARTICLE.replace("A repeated durable fact.", "A repeated durable fact, UPSTREAM H."),
        "Upstream hand edit H",
    )
    _rewrite(
        writer,
        base,
        "knowledge/third.md",
        THIRD + "\nRewrite Y drops D and H.\n",
        "Rewrite drops D and H",
    )
    run_git(kb.content, "config", "core.logAllRefUpdates", "false")
    run_git(kb.content, "fetch", "-q", "origin")
    run_git(kb.content, "reflog", "expire", "--expire=now", "--all")

    refusal = kb("curate", "finish", second)
    assert refusal.returncode == 1
    reviewed = _reviewed_sha(refusal.stderr, second)
    rebased = kb("curate", "rebase", second, reviewed)
    assert rebased.returncode == 0, rebased.stderr
    finished = kb("curate", "finish", second)
    assert finished.returncode == 0, finished.stderr

    _assert_dropped_commit_absent(kb, "knowledge/third.md")
    assert "BATCH A" in _origin_text(kb, "knowledge/workflow.md")
    assert "BATCH B" in _origin_text(kb, "knowledge/second.md")


@pytest.mark.parametrize("case", ["otherbranch", "stash", "midrebase-hand"])
def test_abandon_refuses_while_a_commit_stash_or_rebase_holds_the_batch(
    tmp_path: Path, case: str
) -> None:
    kb = _remote_kb(tmp_path)
    base = _head(kb)
    writer = _clone(kb)
    _push(
        writer,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "Mistaken hand edit D.")
        + "\n## 3. Mistake\n\nMISTAKE X.\n",
        "Upstream mistake D",
    )
    synced = kb("sync")
    assert synced.returncode == 0, synced.stderr
    if case == "midrebase-hand":
        run_git(kb.content, "add", "knowledge/other.md")
        _write(
            kb.content,
            "knowledge/other.md",
            OTHER.replace("Other text.", "Other text, LOCAL HAND."),
        )
        run_git(kb.content, "add", "knowledge/other.md")
        run_git(kb.content, "commit", "-q", "-m", "Local hand H")
        _push(
            writer,
            "knowledge/other.md",
            OTHER.replace("Other text.", "Other text, UPSTREAM ON D."),
            "Upstream on D",
        )

    run = _start_batch(kb, "knowledge/workflow.md")
    _write(
        kb.content,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "Curated resolution.")
        + "\n## 3. Mistake\n\nMISTAKE X.\n",
    )
    if case != "stash":
        committed = kb("curate", "finish", run, "--no-push")
        assert committed.returncode == 0, committed.stderr
    if case == "midrebase-hand":
        _rewrite(
            writer,
            base,
            "knowledge/other.md",
            OTHER.replace("Other text.", "Other text, REWRITE Y."),
            "Rewrite Y drops D",
        )
    else:
        _rewrite(
            writer,
            base,
            "knowledge/third.md",
            THIRD + "\nRewrite Y drops D.\n",
            "Rewrite Y drops D",
        )

    if case == "otherbranch":
        run_git(kb.content, "checkout", "-q", "-b", "side", base)
    elif case == "stash":
        run_git(kb.content, "stash", "push", "-q", "-u")
    else:
        refusal = kb("curate", "finish", run)
        reviewed = _reviewed_sha(refusal.stderr, run)
        stopped = kb("curate", "rebase", run, reviewed)
        assert stopped.returncode == 1
        assert "stopped" in stopped.stderr

    run_git(kb.content, "fetch", "-q", "origin")
    before_refs = (_ref(kb, run, "base"), _ref(kb, run, "upstream"))
    abandoned = kb("curate", "abandon", run)
    assert abandoned.returncode == 1
    if case == "midrebase-hand":
        assert "a rebase is in progress" in abandoned.stderr
    elif case == "otherbranch":
        assert "still holds batch" in abandoned.stderr
    else:
        assert "still holds batch" in abandoned.stderr
    assert (_ref(kb, run, "base"), _ref(kb, run, "upstream")) == before_refs

    if case == "otherbranch":
        run_git(kb.content, "checkout", "-q", "main")
    elif case == "stash":
        run_git(kb.content, "stash", "pop", "-q")
    else:
        run_git(kb.content, "rebase", "--abort")
    _assert_dropped_commit_absent(kb, "knowledge/workflow.md")


def test_open_batch_without_refs_is_refused_when_fetched_head_was_rewritten(
    tmp_path: Path,
) -> None:
    kb = _remote_kb(tmp_path)
    base = _head(kb)
    writer = _clone(kb)
    _push(
        writer,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "Mistaken hand edit D.")
        + "\n## 3. Mistake\n\nMISTAKE X.\n",
        "Upstream mistake D",
    )
    synced = kb("sync")
    assert synced.returncode == 0, synced.stderr
    run = _start_batch(kb, "knowledge/workflow.md")
    _write(
        kb.content,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "Curated resolution.")
        + "\n## 3. Mistake\n\nMISTAKE X.\n",
    )
    _rewrite(
        writer,
        base,
        "knowledge/third.md",
        THIRD + "\nRewrite Y drops D.\n",
        "Rewrite Y drops D",
    )
    run_git(kb.content, "fetch", "-q", "origin")
    _delete_refs(kb, run)

    refused = kb("curate", "finish", run)

    assert refused.returncode == 1
    assert "rewritten" in refused.stderr
    assert "batch not found" not in refused.stderr
    assert _ref(kb, run, "base") is None
    assert _ref(kb, run, "upstream") is None
    _assert_dropped_commit_absent(kb, "knowledge/workflow.md")


def test_abandon_and_doctor_find_batch_in_linked_subdirectory_worktree(
    tmp_path: Path,
) -> None:
    main = make_subdirectory_kb(make_remote_git_kb(tmp_path), name="content")
    linked = make_linked_worktree_kb(main)
    _write(linked.content, "knowledge/workflow.md", ARTICLE)
    run_git(linked.content, "add", "knowledge/workflow.md")
    run_git(linked.content, "commit", "-q", "-m", "Add workflow page")
    run = _start_batch(linked, "knowledge/workflow.md")

    assert (linked.content / "observations/batches" / f"{run}.json").is_file()
    diagnosis = main("doctor")
    assert f"orphaned curation ref refs/kb/curate/{run}" not in diagnosis.stdout
    refs_before = (_ref(main, run, "base"), _ref(main, run, "upstream"))

    abandoned = main("curate", "abandon", run)

    assert abandoned.returncode == 1
    assert "open in another worktree" in abandoned.stderr
    assert (_ref(main, run, "base"), _ref(main, run, "upstream")) == refs_before


@pytest.mark.parametrize("case", ["legacy-two", "single-after"])
def test_legacy_batch_ranges_finish_after_later_local_commits(tmp_path: Path, case: str) -> None:
    kb = _remote_kb(tmp_path)
    first_page = "knowledge/workflow.md"
    second_page = "knowledge/second.md"
    if case == "single-after":
        run = _start_batch(kb, first_page)
        _write(
            kb.content,
            first_page,
            ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, BATCH."),
        )
        committed = kb("curate", "finish", run, "--no-push")
        assert committed.returncode == 0, committed.stderr
        hand_text = _origin_text(kb, second_page).replace(
            "Second text.", "Second text, LOCAL HAND."
        )
        _write(kb.content, second_page, hand_text)
        run_git(kb.content, "add", second_page)
        run_git(kb.content, "commit", "-q", "-m", "Local hand after batch")
        reviewed = _head(kb)
        rebased = kb("curate", "rebase", run, reviewed)
        assert rebased.returncode == 0, rebased.stderr
        finished = kb("curate", "finish", run)
        assert finished.returncode == 0, finished.stderr
        assert "BATCH" in _origin_text(kb, first_page)
        assert "LOCAL HAND" in _origin_text(kb, second_page)
        return

    first = _start_batch(kb, first_page)
    _write(
        kb.content,
        first_page,
        ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, BATCH ONE."),
    )
    committed = kb("curate", "finish", first, "--no-push")
    assert committed.returncode == 0, committed.stderr
    _delete_refs(kb, first)
    run_git(kb.content, "update-ref", "-d", "refs/remotes/origin/main")

    second = _start_batch(kb, second_page)
    run_git(kb.content, "stash", "push", "-q", "-u")
    second_text = (kb.content / second_page).read_text(encoding="utf-8")
    hand_text = second_text.replace("Second text.", "Second text, LOCAL HAND H2.")
    _write(kb.content, second_page, hand_text)
    run_git(kb.content, "add", second_page)
    run_git(kb.content, "commit", "-q", "-m", "Hand H2 after batch start")
    run_git(kb.content, "stash", "pop", "-q")
    _write(
        kb.content,
        second_page,
        (kb.content / second_page)
        .read_text(encoding="utf-8")
        .replace("# Second", "# Second BATCH TWO"),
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

    assert "BATCH ONE" in _origin_text(kb, first_page)
    assert "BATCH TWO" in _origin_text(kb, second_page)
    assert "LOCAL HAND H2" in _origin_text(kb, second_page)


@pytest.mark.parametrize(
    ("case", "target"),
    [
        ("legacy", "tip"),
        ("baseonly-trackingdeleted", "tip"),
        ("reflogoff", "tip"),
        ("reflogoff", "old"),
    ],
    ids=["legacy", "baseonly-trackingdeleted", "reflogoff-tip", "reflogoff-old"],
)
def test_legacy_batch_review_refuses_then_drops_untracked_commit(
    tmp_path: Path, case: str, target: str
) -> None:
    kb = _remote_kb(tmp_path)
    base = _head(kb)
    writer = _clone(kb)
    _push(
        writer,
        "knowledge/workflow.md",
        ARTICLE + "\n## 3. Mistake\n\nMISTAKE X.\n",
        "Upstream mistake D",
    )
    if case == "reflogoff":
        run_git(kb.content, "config", "core.logAllRefUpdates", "false")
        run_git(kb.content, "reflog", "expire", "--expire=now", "--all")
    synced = kb("sync")
    assert synced.returncode == 0, synced.stderr
    if case == "baseonly-trackingdeleted":
        run_git(kb.content, "update-ref", "-d", "refs/remotes/origin/main")
    run = _start_batch(kb, "knowledge/workflow.md")
    workflow = kb.content / "knowledge/workflow.md"
    workflow.write_text(
        workflow.read_text(encoding="utf-8").replace(
            "A durable workflow fact.", "A durable workflow fact, batch."
        ),
        encoding="utf-8",
    )
    committed = kb("curate", "finish", run, "--no-push")
    assert committed.returncode == 0, committed.stderr
    if case == "legacy":
        _delete_refs(kb, run)
    if case == "reflogoff":
        run_git(kb.content, "update-ref", "-d", f"refs/kb/curate/{run}/upstream")

    upstream = _rewrite(
        writer,
        base,
        "knowledge/third.md",
        THIRD + "\nRewrite drops D.\n",
        "Rewrite drops D",
    )
    run_git(kb.content, "fetch", "-q", "origin")
    if case == "reflogoff":
        run_git(kb.content, "reflog", "expire", "--expire=now", "--all")
    refused = kb("curate", "finish", run)
    assert refused.returncode == 1
    reviewed_tip = _reviewed_sha(refused.stderr, run)
    reviewed = base if target == "old" else reviewed_tip
    parent = run_git(kb.content, "rev-parse", "HEAD^").strip()

    guard = kb("curate", "rebase", run, reviewed)
    assert guard.returncode == 1
    assert "has no upstream ref" in guard.stderr
    _assert_no_ref_recovery_message(guard.stderr, run, reviewed, parent)

    run_git(kb.content, "rebase", "--onto", reviewed, parent)
    recorded = kb("curate", "rebase", run, reviewed)
    assert recorded.returncode == 0, recorded.stderr
    assert _ref(kb, run, "base") == reviewed
    assert _ref(kb, run, "upstream") == upstream
    finished = kb("curate", "finish", run)
    if finished.returncode != 0:
        next_review = _reviewed_sha(finished.stderr, run)
        _finish_reviewed(kb, run, next_review)
    _assert_dropped_commit_absent(kb, "knowledge/workflow.md")
    assert "A durable workflow fact, batch." in _origin_text(kb, "knowledge/workflow.md")


@pytest.mark.parametrize("with_reflog", [True, False])
def test_no_ref_keep_path_publishes_the_unpushed_observation(
    tmp_path: Path, with_reflog: bool
) -> None:
    kb = _remote_kb(tmp_path)
    run = _start_batch(kb, "knowledge/workflow.md")

    observed = kb("observe", "--title", "Local observation", "--body", "Keep this local commit.")
    assert observed.returncode == 0, observed.stderr
    match = re.search(r"Wrote: (observations/pending/[^\n]+)", observed.stdout)
    assert match is not None, observed.stdout
    observation_path = match.group(1)
    local_commit = _head(kb)

    _write(
        kb.content,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, batch."),
    )
    committed = kb("curate", "finish", run, "--no-push")
    assert committed.returncode == 0, committed.stderr
    parent = run_git(kb.content, "rev-parse", "HEAD^").strip()
    assert parent == local_commit

    writer = _clone(kb)
    reviewed = _push(
        writer,
        "knowledge/third.md",
        THIRD + "\nIndependent upstream edit.\n",
        "Independent upstream edit",
    )
    _delete_refs(kb, run)
    run_git(kb.content, "fetch", "-q", "origin")
    if not with_reflog:
        run_git(kb.content, "config", "core.logAllRefUpdates", "false")
        run_git(kb.content, "reflog", "expire", "--expire=now", "--all")
    refused = kb("curate", "rebase", run, reviewed)
    assert refused.returncode == 1
    assert "has no upstream ref" in refused.stderr
    _assert_no_ref_recovery_message(refused.stderr, run, reviewed, parent)

    kept = kb("curate", "rebase", run, parent)
    assert kept.returncode == 0, kept.stderr
    finished = kb("curate", "finish", run)
    assert finished.returncode == 0, finished.stderr
    assert "A durable workflow fact, batch." in _origin_text(kb, "knowledge/workflow.md")
    assert kb.origin is not None
    assert "Keep this local commit." in run_git(
        kb.origin, "show", f"refs/heads/main:{observation_path}"
    )
    assert "Observe: Local observation" in _origin_log(kb)


def _continue_conflicted_batch(kb: Kb) -> None:
    _write(
        kb.content,
        "knowledge/workflow.md",
        ARTICLE.replace("A durable workflow fact.", "Curated resolution."),
    )
    run_git(kb.content, "add", "knowledge/workflow.md")
    run_git(kb.content, "-c", "core.editor=true", "rebase", "--continue")


@pytest.mark.parametrize("case", ["moved-again", "old-ancestor", "other-branch", "overlap-old"])
def test_reviewed_rebase_refuses_stale_ancestor_and_foreign_shas(tmp_path: Path, case: str) -> None:
    if case == "overlap-old":
        kb = _remote_kb(tmp_path)
        base = _head(kb)
        writer = _clone(kb)
        run = _start_batch(kb, "knowledge/workflow.md")
        _write(
            kb.content,
            "knowledge/workflow.md",
            ARTICLE.replace("A durable workflow fact.", "A durable workflow fact, BATCH."),
        )
        committed = kb("curate", "finish", run, "--no-push")
        assert committed.returncode == 0, committed.stderr
        _push(
            writer,
            "knowledge/workflow.md",
            ARTICLE.replace("A repeated durable fact.", "A repeated durable fact, UPSTREAM."),
            "Upstream overlap",
        )
        refusal = kb("curate", "finish", run)
        assert refusal.returncode == 1
        overlap = kb("curate", "rebase", run, base)
        assert overlap.returncode == 1
        assert "overlap" in overlap.stderr.lower()
        still_refused = kb("curate", "finish", run)
        assert still_refused.returncode == 1
        assert "BATCH" not in _origin_text(kb, "knowledge/workflow.md")
        assert "UPSTREAM" in _origin_text(kb, "knowledge/workflow.md")
        return

    kb, writer, run, base, reviewed, _ = _dropped_batch(tmp_path)
    refs_before = (_ref(kb, run, "base"), _ref(kb, run, "upstream"))
    stopped = kb("curate", "rebase", run, reviewed)
    assert stopped.returncode == 1
    assert "stopped" in stopped.stderr
    _continue_conflicted_batch(kb)

    if case == "moved-again":
        _push(
            writer,
            "knowledge/other.md",
            OTHER.replace("Other text.", "Other text, U2."),
            "Move upstream again",
        )
        target = reviewed
    elif case == "old-ancestor":
        target = base
    else:
        run_git(kb.content, "branch", "side", base)
        run_git(kb.content, "checkout", "-q", "side")
        _write(
            kb.content,
            "knowledge/other.md",
            OTHER.replace("Other text.", "Other text, SIDE."),
        )
        run_git(kb.content, "add", "knowledge/other.md")
        run_git(kb.content, "commit", "-q", "-m", "Side commit")
        target = _head(kb)
        run_git(kb.content, "checkout", "-q", "main")

    refused = kb("curate", "rebase", run, target)
    assert refused.returncode == 1
    assert "upstream history" in refused.stderr or "not an ancestor" in refused.stderr
    assert (_ref(kb, run, "base"), _ref(kb, run, "upstream")) == refs_before
    _assert_dropped_commit_absent(kb, "knowledge/workflow.md")
    if case == "moved-again":
        assert "checked commit" in refused.stderr
        assert f"kb curate rebase {run}" in refused.stderr
