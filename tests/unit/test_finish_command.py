"""In-process tests for `kb curate finish`: refusals, commit failures, and publication outcomes.

The subprocess tests in tests/e2e/test_finish.py show the observable contract. These tests
run the same code in process, so every branch counts toward coverage, and they force the
Git failures that a healthy repository never produces.
"""

import os
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from kb import batch_write, commit, curation, destination_rules, lock, remote, secrets
from kb.commands import curate
from kb.errors import KbError

from . import git_fakes

NOW = "2026-10-26T12:00:00Z"
RUN_RE = re.compile(r"Created batch: ([0-9]{8}T[0-9]{6}-[0-9a-f]{8})\n")
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Finish Test",
    "GIT_AUTHOR_EMAIL": "finish@example.invalid",
    "GIT_COMMITTER_NAME": "Finish Test",
    "GIT_COMMITTER_EMAIL": "finish@example.invalid",
}
ARTICLE = (
    "---\ntitle: Workflow\nupdated: 2026-10-20\n---\n# Workflow\n\n## 1. Fact\n\nA durable fact.\n"
)


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout


@pytest.fixture
def make_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Path]:
    """Create a content repository, optionally with a bare origin, and point kb at it."""
    for name, value in GIT_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("KB_NOW", NOW)
    monkeypatch.setenv("KB_TODAY", "2026-10-26")

    def make(*, origin: bool = True) -> Path:
        root = tmp_path / "content"
        (root / "knowledge").mkdir(parents=True)
        (root / "observations" / "pending").mkdir(parents=True)
        (root / "questions" / "open").mkdir(parents=True)
        (root / "knowledge" / "workflow.md").write_text(ARTICLE, encoding="utf-8")
        git(root, "init", "-q", "-b", "main")
        git(root, "add", "--all")
        git(root, "commit", "-q", "-m", "Seed")
        if origin:
            bare = tmp_path / "origin.git"
            git(tmp_path, "init", "--bare", "-q", "-b", "main", str(bare))
            git(root, "remote", "add", "origin", str(bare))
            git(root, "push", "-q", "--set-upstream", "origin", "main")
        monkeypatch.setenv("KB_CONTENT", str(root))
        return root

    return make


def _run(capsys: pytest.CaptureFixture[str], *words: str) -> tuple[int, str, str]:
    """Run the curate command in process, as the CLI would report it."""
    arguments = list(words[1:] if words[:1] == ("curate",) else words)
    try:
        code = curate.run(arguments)
        error = ""
    except KbError as failure:
        code, error = 1, f"{failure}\n"
    captured = capsys.readouterr()
    return code, captured.out, captured.err + error


def _observe(root: Path, name: str) -> None:
    (root / "observations" / "pending" / name).write_text(
        f"---\ntitle: {name}\ncreated: 2026-10-24\n---\n\nEvidence.\n", encoding="utf-8"
    )
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", f"Add {name}")


def _start(capsys: pytest.CaptureFixture[str], *names: str) -> str:
    code, out, err = _run(capsys, "curate", "start", "--no-sync", "--max-bytes", "100000", *names)
    assert code == 0, err
    match = RUN_RE.search(out)
    assert match is not None, out
    return match.group(1)


def _settled(root: Path, capsys: pytest.CaptureFixture[str]) -> str:
    """A committed fixture with one settled batch: one ephemeral member."""
    _observe(root, "one.md")
    run = _start(capsys, "one.md")
    code, _, err = _run(
        capsys, "curate", "complete", run, "one.md", "--disposition", "ephemeral", "--reason", "x"
    )
    assert code == 0, err
    return run


def _patch_git(monkeypatch: pytest.MonkeyPatch, **overrides: CompletedProcess[str]) -> None:
    """Replace the result of any Git call whose words include a key, and run the rest."""
    git_fake = git_fakes.install(monkeypatch)
    real = git_fake.real_run

    def fake(root: Path, *words: str) -> CompletedProcess[str]:
        for word, result in overrides.items():
            if word in words:
                return result
        return real(root, *words)

    git_fake.wrap(fake)


def _completed(code: int, stderr: str = "") -> CompletedProcess[str]:
    return CompletedProcess(["git"], code, "", stderr)


def test_finish_refuses_an_archive_interrupted_before_completion(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content()
    member = curation.begin_archive(
        curation.Member("one.md", "a" * 64, 3), "ephemeral", [], "Stopped", "b" * 64
    )
    batch = curation.make_batch(
        "20261026T120000-a1b2c3d4", datetime(2026, 10, 26, 12, tzinfo=UTC), 100, [member]
    )
    manifest = root / "observations" / "batches" / f"{batch.id}.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(curation.render_batch(batch), encoding="utf-8")

    code, _, err = _run(capsys, "curate", "finish", batch.id)

    assert code == 1
    assert "archive is interrupted for one.md; resume: kb curate complete" in err


def test_finish_refuses_a_batch_with_pending_work(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content()
    _observe(root, "open.md")
    run = _start(capsys, "open.md")

    code, _, err = _run(capsys, "curate", "finish", run)

    assert code == 1
    assert f"batch has pending work; run: kb curate status {run}" in err


@pytest.mark.parametrize(
    ("origin", "detach", "message"),
    [
        (True, True, "HEAD is detached"),
        (False, False, "no origin remote; use --no-push to commit locally"),
    ],
)
def test_finish_refuses_before_writing_when_the_branch_or_origin_is_unusable(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    origin: bool,
    detach: bool,
    message: str,
) -> None:
    root = make_content(origin=origin)
    run = _settled(root, capsys)
    if detach:
        git(root, "checkout", "-q", "--detach")
    head = git(root, "rev-parse", "HEAD")

    code, _, err = _run(capsys, "curate", "finish", run)

    assert code == 1
    assert message in err
    assert git(root, "rev-parse", "HEAD") == head


def test_finish_refuses_staged_changes_and_unrelated_paths_with_a_count(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    (root / "staged.txt").write_text("staged\n", encoding="utf-8")
    git(root, "add", "--", "staged.txt")

    code, _, err = _run(capsys, "curate", "finish", run)

    assert code == 1
    assert "the index has staged changes: staged.txt" in err
    git(root, "rm", "-q", "--cached", "--", "staged.txt")
    (root / "staged.txt").unlink()
    for number in range(9):
        (root / f"loose-{number}.txt").write_text("loose\n", encoding="utf-8")

    code, _, err = _run(capsys, "curate", "finish", run)

    assert code == 1
    assert "loose-0.txt, loose-1.txt" in err
    assert "loose-7.txt, and 1 more" in err


def test_a_blocking_finding_refuses_publication_and_writes_nothing(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    (root / "knowledge" / "workflow.md").write_text(ARTICLE + "\n# Second\n", encoding="utf-8")
    head = git(root, "rev-parse", "HEAD")

    code, _, err = _run(capsys, "curate", "finish", run)

    assert code == 1
    assert "validation refused publication; nothing was written" in err
    assert "  knowledge/workflow.md:" in err
    assert git(root, "rev-parse", "HEAD") == head
    assert git(root, "diff", "--cached", "--name-only") == ""


def test_preexisting_warnings_are_summarized_before_the_commit(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content()
    (root / "knowledge" / "old.md").write_text(
        ARTICLE + "\n[Broken](missing.md)\n",
        encoding="utf-8",
    )
    for index in range(6):
        (root / "knowledge" / f"legacy-{index}.md").write_text(
            ARTICLE.replace("\n---\n# Workflow", "\nverified: invalid\n---\n# Workflow"),
            encoding="utf-8",
        )
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", "Add a preexisting problem")
    run = _settled(root, capsys)

    code, out, err = _run(capsys, "curate", "finish", run, "--no-push")

    assert code == 0, err
    assert "Preexisting (not blocking): 1\n  knowledge/old.md:" in out
    assert "Preexisting warnings in unchanged articles: 6 (run kb lint for details)" in out
    assert len(out.splitlines()) == 5


def test_a_rejecting_hook_is_reported_and_its_staging_is_undone(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'hook: refused in process' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)

    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")

    assert code == 1
    assert "commit failed" in err
    assert "hook: refused in process" in err
    assert git(root, "diff", "--cached", "--name-only") == ""


def test_a_failed_unstage_after_a_rejected_commit_is_reported(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho refused >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    _patch_git(monkeypatch, reset=_completed(1, "index locked"))

    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")

    assert code == 1
    assert "cannot unstage the publication set; inspect Git status: index locked" in err


def test_a_failed_stage_is_unstaged_and_reported(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    batch = curate._read_batch(root, run)
    paths = tuple(change.path for change in curate._publication_changes(root, batch))
    before_head = git(root, "rev-parse", "HEAD").strip()
    before_index = git(root, "write-tree").strip()
    before_status = git(root, "status", "--porcelain")
    before_files = {
        path: (root / path).read_bytes() if (root / path).exists() else None for path in paths
    }
    fake = git_fakes.install(monkeypatch)
    real_git = fake.real_run

    def stage_then_fail(worktree: Path, *words: str) -> CompletedProcess[str]:
        result = real_git(worktree, *words)
        if "add" in words and result.returncode == 0:
            return _completed(1, "fatal: disk full")
        return result

    fake.wrap(stage_then_fail)

    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")

    assert code == 1
    assert "cannot stage the publication set: fatal: disk full" in err
    assert git(root, "rev-parse", "HEAD").strip() == before_head
    assert git(root, "write-tree").strip() == before_index
    assert git(root, "status", "--porcelain") == before_status
    assert {
        path: (root / path).read_bytes() if (root / path).exists() else None for path in paths
    } == before_files
    assert git(root, "diff", "--cached", "--name-only") == ""


def test_a_staged_set_that_differs_from_the_publication_set_is_refused(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    _patch_git(monkeypatch, add=_completed(0))

    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")

    assert code == 1
    assert "staged set differs from the publication set" in err
    assert "nothing committed" in err
    assert git(root, "diff", "--cached", "--name-only") == ""


def test_a_secret_match_in_the_message_is_an_internal_error(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    monkeypatch.setattr(secrets, "findings", lambda *_args: [("Fake", 1)])

    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")

    assert code == 1
    assert "matched a secret check (Fake); internal error" in err


@pytest.mark.parametrize("failure", ["scan", "scratch", "interrupt"])
def test_precommit_failure_unstages_publication_without_changing_worktree(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    batch = curate._read_batch(root, run)
    paths = tuple(change.path for change in curate._publication_changes(root, batch))
    before_head = git(root, "rev-parse", "HEAD").strip()
    before_index = git(root, "write-tree").strip()
    before_status = git(root, "status", "--porcelain")
    before_files = {
        path: (root / path).read_bytes() if (root / path).exists() else None for path in paths
    }
    real_write_scratch = batch_write._write_scratch_file

    def assert_real_staging() -> None:
        assert set(git(root, "diff", "--cached", "--name-only").splitlines()) == set(paths)

    if failure == "scan":

        def fail_scan(_git_directory: Path, _message: str, _who: str) -> None:
            assert_real_staging()
            raise OSError("injected message scan failure")

        monkeypatch.setattr(batch_write, "_scan_message", fail_scan)
    elif failure == "interrupt":

        def interrupt_scan(_git_directory: Path, _message: str, _who: str) -> None:
            assert_real_staging()
            raise KeyboardInterrupt

        monkeypatch.setattr(batch_write, "_scan_message", interrupt_scan)
    else:
        scratch_writes = 0

        def fail_commit_message_scratch(git_directory: Path, content: bytes, who: str) -> Path:
            nonlocal scratch_writes
            scratch_writes += 1
            if scratch_writes == 2:
                assert_real_staging()
                raise OSError("injected commit message scratch failure")
            return real_write_scratch(git_directory, content, who)

        monkeypatch.setattr(batch_write, "_write_scratch_file", fail_commit_message_scratch)

    if failure == "interrupt":
        with pytest.raises(KeyboardInterrupt):
            _run(capsys, "curate", "finish", run, "--no-push")
    else:
        code, _, err = _run(capsys, "curate", "finish", run, "--no-push")
        assert code == 1
        assert "injected" in err

    assert git(root, "rev-parse", "HEAD").strip() == before_head
    assert git(root, "write-tree").strip() == before_index
    assert git(root, "status", "--porcelain") == before_status
    after_files = {
        path: (root / path).read_bytes() if (root / path).exists() else None for path in paths
    }
    assert after_files == before_files
    assert list((root / ".git" / "kb-tmp").iterdir()) == []


def test_precommit_failure_reports_unstage_error_and_still_cleans_scratch(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    batch = curate._read_batch(root, run)
    paths = tuple(change.path for change in curate._publication_changes(root, batch))
    before_files = {
        path: (root / path).read_bytes() if (root / path).exists() else None for path in paths
    }
    fake = git_fakes.install(monkeypatch)
    real_git = fake.real_run

    def fail_unstage(worktree: Path, *words: str) -> CompletedProcess[str]:
        if "reset" in words:
            return _completed(1, "index locked")
        return real_git(worktree, *words)

    def fail_scan(_git_directory: Path, _message: str, _who: str) -> None:
        raise OSError("scan failed")

    monkeypatch.setattr(batch_write, "_scan_message", fail_scan)
    fake.wrap(fail_unstage)

    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")

    assert code == 1
    assert "scan failed" in err
    assert "cannot unstage the publication set; inspect Git status: index locked" in err
    assert set(git(root, "diff", "--cached", "--name-only").splitlines()) == set(paths)
    assert {
        path: (root / path).read_bytes() if (root / path).exists() else None for path in paths
    } == before_files
    assert list((root / ".git" / "kb-tmp").iterdir()) == []


@pytest.mark.parametrize("outcome", ["returned_error", "interruption"])
def test_curation_preserves_a_commit_when_its_result_is_lost(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    before_head = git(root, "rev-parse", "HEAD").strip()
    fake = git_fakes.install(monkeypatch)
    real_git = fake.real_run

    def lose_commit_result(worktree: Path, *words: str) -> CompletedProcess[str]:
        result = real_git(worktree, *words)
        if words[0] == "commit" and result.returncode == 0:
            if outcome == "interruption":
                raise KeyboardInterrupt
            return _completed(128, "commit result interrupted")
        return result

    fake.wrap(lose_commit_result)

    if outcome == "interruption":
        with pytest.raises(KeyboardInterrupt):
            _run(capsys, "curate", "finish", run, "--no-push")
    else:
        code, out, err = _run(capsys, "curate", "finish", run, "--no-push")
        assert code == 0, err
        assert out.startswith("Commit: ")
        assert out.endswith("Committed locally; not published\n")
        assert (
            "curate: warning: committed, but Git reported an error: commit result interrupted"
            in err
        )

    assert git(root, "rev-parse", "HEAD").strip() != before_head
    assert git(root, "status", "--porcelain") == ""
    assert list((root / ".git" / "kb-tmp").iterdir()) == []


def test_curation_preserves_publication_when_commit_outcome_is_unknown(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    before_head = git(root, "rev-parse", "HEAD").strip()
    fake = git_fakes.install(monkeypatch)
    real_git = fake.real_run
    committed = False

    def hide_head_after_commit(worktree: Path, *words: str) -> CompletedProcess[str]:
        nonlocal committed
        if committed and words[:3] == ("rev-parse", "--verify", "HEAD"):
            return _completed(1, "HEAD inspection unavailable")
        result = real_git(worktree, *words)
        if words[0] == "commit" and result.returncode == 0:
            committed = True
            return _completed(128, "commit result interrupted")
        return result

    fake.wrap(hide_head_after_commit)

    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")

    assert code == 1
    assert "commit outcome is uncertain" in err
    assert "HEAD inspection unavailable" in err
    assert git(root, "rev-parse", "HEAD").strip() != before_head
    assert git(root, "status", "--porcelain") == ""
    assert list((root / ".git" / "kb-tmp").iterdir()) == []


def test_publication_reports_each_remote_failure_and_keeps_the_commit(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    outcomes = [
        (
            remote.Result(errors=("sync: rebase onto origin/main failed; local commits kept",)),
            "Resolve the conflict, then run: kb sync",
        ),
        (
            remote.Result(errors=("sync: push origin/main failed: refused",)),
            "Resolve the cause, then run: kb sync",
        ),
        (
            remote.Result(skipped_dirty=("loose.txt",)),
            "uncommitted changes: loose.txt",
        ),
    ]
    for outcome, expected in outcomes:
        monkeypatch.setattr(remote, "synchronize", lambda *_args, value=outcome, **_kw: value)
        code, _, err = _run(capsys, "curate", "finish", run)
        assert code == 1
        assert "Committed locally; not published" in err
        assert expected in err


def test_publication_reports_a_commit_that_origin_already_has(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")
    assert code == 0, err
    commit = git(root, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(
        remote, "synchronize", lambda *_args, **_kw: remote.Result(already_in_sync=True)
    )

    code, out, err = _run(capsys, "curate", "finish", run)

    assert code == 0, err
    assert out == f"Already published: {commit}\n"


def test_no_push_then_publish_then_no_push_again_follows_the_remote_state(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    code, out, _ = _run(capsys, "curate", "finish", run, "--no-push")
    assert code == 0
    commit = git(root, "rev-parse", "HEAD").strip()
    assert out.endswith("Committed locally; not published\n")

    code, out, _ = _run(capsys, "curate", "finish", run, "--no-push")
    assert code == 0
    assert out == f"Commit: {commit}\nCommitted locally; not published\n"

    code, out, err = _run(capsys, "curate", "finish", run)
    assert code == 0, err
    assert out == "Published: origin/main\n"

    code, out, _ = _run(capsys, "curate", "finish", run, "--no-push")
    assert code == 0
    assert out == f"Already published: {commit}\n"

    code, out, _ = _run(capsys, "curate", "status", run)
    assert code == 0
    assert f"Batch is published as {commit}." in out


def test_status_reports_a_committed_batch_that_is_not_published(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    assert _run(capsys, "curate", "finish", run, "--no-push")[0] == 0
    commit = git(root, "rev-parse", "HEAD").strip()

    code, out, _ = _run(capsys, "curate", "status", run)

    assert code == 0
    assert f"Committed locally; not published: {commit}. Run: kb curate finish {run}" in out


def test_help_and_usage_errors_need_no_batch(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out, err = _run(capsys, "curate", "finish", "--help")
    assert (code, err) == (0, "")
    assert out

    code, out, usage = _run(capsys, "curate", "finish")
    assert (code, out) == (1, "")
    assert usage

    monkeypatch.setenv("KB_LOCK_WAIT", "soon")
    code, out, err = _run(capsys, "curate", "finish", "20261026T120000-deadbeef")
    assert (code, out, err) == (1, "", usage)


def test_a_busy_lock_and_wrapped_failures_are_reported(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)

    def busy(*_args: object) -> object:
        raise lock.LockBusy(2)

    @contextmanager
    def nothing(*_args: object) -> Iterator[None]:
        yield

    monkeypatch.setattr(lock, "write_lock", busy)
    assert (
        "content repository is busy (waited 2s for the lock)"
        in _run(capsys, "curate", "finish", run)[2]
    )
    monkeypatch.setattr(lock, "write_lock", nothing)
    for raised, expected in [
        (curation.StateError("bad manifest"), "curate: bad manifest"),
        (OSError("disk gone"), "curate: disk gone"),
        (KbError("plain failure"), "curate: plain failure"),
        (KbError("curate: already prefixed"), "curate: already prefixed"),
    ]:

        def failing(*_args: object, error: BaseException = raised, **_kwargs: object) -> int:
            raise error

        monkeypatch.setattr(curate, "_finish", failing)
        assert _run(capsys, "curate", "finish", run)[2] == f"{expected}\n"


def test_committed_batch_is_found_in_full_history_when_its_base_is_not_an_ancestor(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    assert _run(capsys, "curate", "finish", run, "--no-push")[0] == 0
    commit = git(root, "rev-parse", "HEAD").strip()
    batch = curation.load_batch(
        (root / "observations" / "batches" / f"{run}.json").read_text(encoding="utf-8")
    )
    unrelated = curation.make_batch(
        batch.id,
        datetime(2026, 10, 26, 12, tzinfo=UTC),
        100,
        batch.members,
        base_commit="a" * 40,
    )

    assert curate._committed_batch(root, unrelated) == commit
    assert curate._committed_batch(root.parent, unrelated) is None


def test_git_queries_report_absence_outside_a_repository(tmp_path: Path) -> None:
    with pytest.raises(KbError, match="curate: cannot inspect Git status"):
        batch_write._git_output(tmp_path, "status", message="cannot inspect Git status")
    assert curate._branch(tmp_path) is None
    assert curate._has_origin(tmp_path) is False
    assert curate._is_ancestor(tmp_path, "a" * 40, "b" * 40) is False


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("??", "A"),
        (" D", "D"),
        ("D ", "D"),
        (" T", "T"),
        ("MM", "M"),
        (" M", "M"),
        ("A ", "A"),
    ],
)
def test_worktree_codes_map_to_git_status_letters(code: str, status: str) -> None:
    assert curate._change_status(code) == status


def test_finish_refuses_newly_broken_incoming_anchors_before_staging(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content(origin=False)
    source = ARTICLE + "\nSee [workflow](workflow.md#2).\n"
    (root / "knowledge/index.md").write_text(source, encoding="utf-8")
    (root / "knowledge/workflow.md").write_text(ARTICLE + "\n## 2. Second\n", encoding="utf-8")
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", "Seed valid incoming reference")
    run = _settled(root, capsys)
    (root / "knowledge/workflow.md").write_text(ARTICLE, encoding="utf-8")
    before = git(root, "write-tree")
    head = git(root, "rev-parse", "HEAD")

    code, out, err = _run(capsys, "finish", run, "--no-push")

    assert code == 1
    assert out == ""
    assert "missing local Markdown link anchor '#2'" in err
    assert git(root, "write-tree") == before
    assert git(root, "rev-parse", "HEAD") == head
    assert (root / "knowledge/index.md").read_text(encoding="utf-8") == source
    assert (root / "knowledge/workflow.md").read_text(encoding="utf-8") == ARTICLE


@pytest.mark.parametrize("problem", ["modified", "missing", "pending"])
def test_finish_rechecks_completed_archives_before_staging(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str], problem: str
) -> None:
    root = make_content(origin=False)
    run = _settled(root, capsys)
    archive = root / "observations/archived/one.md"
    pending = root / "observations/pending/one.md"
    if problem == "modified":
        archive.write_bytes(archive.read_bytes() + b"\nChanged after completion.\n")
    elif problem == "missing":
        archive.unlink()
    else:
        pending.write_text(git(root, "show", "HEAD:observations/pending/one.md"), encoding="utf-8")
    before = git(root, "write-tree")
    head = git(root, "rev-parse", "HEAD")
    files = {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }

    code, out, err = _run(capsys, "finish", run, "--no-push")

    assert code == 1, (out, err)
    assert out == ""
    assert "one.md" in err
    assert git(root, "write-tree") == before
    assert git(root, "rev-parse", "HEAD") == head
    assert {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(root).parts
    } == files


@pytest.mark.parametrize("problem", ["heading", "missing"])
def test_finish_rechecks_destinations_recorded_at_completion(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str], problem: str
) -> None:
    root = make_content(origin=False)
    _observe(root, "one.md")
    run = _start(capsys, "one.md")
    article = root / "knowledge/workflow.md"
    article.write_text(ARTICLE + "\nWritten in the batch.\n", encoding="utf-8")
    code, _, err = _run(
        capsys,
        "complete",
        run,
        "one.md",
        "--disposition",
        "incorporated",
        "knowledge/workflow.md#1",
    )
    assert code == 0, err
    if problem == "heading":
        article.write_text(ARTICLE.replace("## 1. Fact", "## 1. Renamed"), encoding="utf-8")
    else:
        article.unlink()
    before = git(root, "write-tree")
    head = git(root, "rev-parse", "HEAD")
    archive = root / "observations/archived/one.md"
    archived = archive.read_bytes()
    manifest = root / "observations/batches" / f"{run}.json"
    manifest_bytes = manifest.read_bytes()

    code, out, err = _run(capsys, "finish", run, "--no-push")

    assert code == 1, (out, err)
    assert out == ""
    assert "destination" in err
    assert git(root, "write-tree") == before
    assert git(root, "rev-parse", "HEAD") == head
    assert archive.read_bytes() == archived
    assert manifest.read_bytes() == manifest_bytes
    if problem == "heading":
        assert article.read_text(encoding="utf-8") == ARTICLE.replace("## 1. Fact", "## 1. Renamed")
    else:
        assert not article.exists()


def test_an_uncertain_curate_commit_reports_the_exact_recovery_text(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    fake = git_fakes.install(monkeypatch)
    committed = False

    def hide_head_after_commit(worktree: Path, *words: str) -> CompletedProcess[str]:
        nonlocal committed
        if committed and words[:3] == ("rev-parse", "--verify", "HEAD"):
            return _completed(1, "HEAD inspection unavailable")
        result = fake.real_run(worktree, *words)
        if words[0] == "commit" and result.returncode == 0:
            committed = True
            return _completed(128, "commit result interrupted")
        return result

    fake.wrap(hide_head_after_commit)

    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")

    paths = git(root, "show", "--format=", "--name-only", "--no-renames", "HEAD").split()
    assert code == 1
    assert err == (
        f"curate: commit outcome is uncertain for {batch_write._listing(paths)}; the publication "
        "files and index were preserved; inspect Git status and HEAD before retrying: "
        "HEAD inspection unavailable\n"
    )


@pytest.mark.parametrize("failing", ["ls-tree", "hash-object", "diff"])
def test_complete_writes_nothing_when_git_cannot_compare_with_the_base(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
) -> None:
    root = make_content(origin=False)
    _observe(root, "one.md")
    run = _start(capsys, "one.md")
    (root / "knowledge/workflow.md").write_text(ARTICLE + "\nNew.\n", encoding="utf-8")
    manifest = root / "observations/batches" / f"{run}.json"
    before = manifest.read_bytes()
    _patch_git(monkeypatch, **{failing: _completed(128, "injected failure\n")})

    code, out, err = _run(
        capsys,
        "complete",
        run,
        "one.md",
        "--disposition",
        "incorporated",
        "knowledge/workflow.md",
    )

    assert (code, out) == (1, "")
    assert "cannot compare knowledge/workflow.md with the batch base: injected failure" in err
    assert manifest.read_bytes() == before
    assert (root / "observations/pending/one.md").is_file()
    assert not (root / "observations/archived/one.md").exists()


@pytest.mark.parametrize("failing", ["unstage", "restore"])
def test_a_failed_rollback_of_a_renumbered_manifest_is_reported(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
) -> None:
    root = make_content(origin=False)
    _observe(root, "one.md")
    run = _start(capsys, "one.md")
    article = root / "knowledge/workflow.md"
    article.write_text(ARTICLE + "\nWritten in the batch.\n", encoding="utf-8")
    locator = "knowledge/workflow.md#1"
    words = ("complete", run, "one.md", "--disposition", "incorporated", locator)
    code, _, err = _run(capsys, *words)
    assert code == 0, err
    moved = ARTICLE.replace("## 1. Fact", "## Zeroth\n\nText.\n\n## 1. Fact")
    article.write_text(moved, encoding="utf-8")
    _patch_git(monkeypatch, commit=_completed(1, "commit rejected"))
    if failing == "unstage":
        monkeypatch.setattr(commit, "unstage", lambda *_args, **_kwargs: "index is locked")
    else:

        def fail(*_args: object) -> None:
            raise OSError("disk gone")

        original = batch_write._replace_manifest_bytes
        calls: Iterator[Callable[..., None]] = iter([original, fail])
        monkeypatch.setattr(
            batch_write, "_replace_manifest_bytes", lambda *values: next(calls)(*values)
        )

    code, out, err = _run(capsys, "finish", run, "--no-push")

    assert code == 1
    assert "Renumbered destination" not in out
    assert "commit rejected" in err
    expected = "index is locked" if failing == "unstage" else "cannot restore the publication files"
    assert expected in err


def test_finish_validates_the_batch_and_compares_an_article_once_for_many_members(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content(origin=False)
    article = root / "knowledge/workflow.md"
    real_validate = curation.validate_batch
    fake = git_fakes.install(monkeypatch)
    real_git = fake.real_run
    validations = 0
    comparisons = 0

    def count_validation(batch: curation.Batch) -> None:
        nonlocal validations
        validations += 1
        real_validate(batch)

    def count_comparison(worktree: Path, *words: str) -> CompletedProcess[str]:
        nonlocal comparisons
        comparisons += "ls-tree" in words
        return real_git(worktree, *words)

    monkeypatch.setattr(curation, "validate_batch", count_validation)
    fake.wrap(count_comparison)
    counts: list[tuple[int, int]] = []
    for size in (1, 5):
        names = [f"batch-{size}-{number}.md" for number in range(size)]
        for name in names:
            _observe(root, name)
        run = _start(capsys, *names)
        article.write_text(ARTICLE + f"\nWritten for {size}.\n", encoding="utf-8")
        for name in names:
            code, _, err = _run(
                capsys,
                "complete",
                run,
                name,
                "--disposition",
                "incorporated",
                "knowledge/workflow.md#1",
            )
            assert code == 0, err
        validations = comparisons = 0
        code, _, err = _run(capsys, "finish", run, "--no-push")
        assert code == 0, err
        counts.append((validations, comparisons))

    assert counts[0][1] > 0
    assert counts[0] == counts[1]


@pytest.mark.parametrize("when", ["before-the-rewrite", "after-the-rewrite"])
def test_rollback_keeps_a_manifest_that_another_writer_changed(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    root = make_content(origin=False)
    _observe(root, "one.md")
    run = _start(capsys, "one.md")
    article = root / "knowledge/workflow.md"
    article.write_text(ARTICLE + "\nWritten in the batch.\n", encoding="utf-8")
    locator = "knowledge/workflow.md#1"
    words = ("complete", run, "one.md", "--disposition", "incorporated", locator)
    code, _, err = _run(capsys, *words)
    assert code == 0, err
    moved = ARTICLE.replace("## 1. Fact", "## Zeroth\n\nText.\n\n## 1. Fact")
    article.write_text(moved, encoding="utf-8")
    manifest = root / "observations/batches" / f"{run}.json"
    edited = manifest.read_bytes() + b"\n"
    module, name = (
        (batch_write, "head_commit")
        if when == "before-the-rewrite"
        else (destination_rules, "require_published")
    )
    original = getattr(module, name)

    def edit_the_manifest(*arguments: object) -> object:
        manifest.write_bytes(edited)
        if when == "after-the-rewrite":
            raise KbError("injected refusal")
        return original(*arguments)

    monkeypatch.setattr(module, name, edit_the_manifest)

    code, _, err = _run(capsys, "finish", run, "--no-push")

    assert code == 1
    assert f"{run}.json changed while this command ran" in err
    assert manifest.read_bytes() == edited
    assert git(root, "diff", "--cached", "--name-only") == ""


def test_worktree_changes_are_empty_in_a_clean_worktree(
    make_content: Callable[..., Path],
) -> None:
    root = make_content(origin=False)

    assert curate.worktree_changes(root) == ((), ())


def test_every_change_is_stray_when_no_batch_is_open(
    make_content: Callable[..., Path],
) -> None:
    root = make_content(origin=False)
    _observe(root, "one.md")
    pending = root / "observations" / "pending" / "one.md"
    pending.write_text(pending.read_text(encoding="utf-8") + "Edited.\n", encoding="utf-8")

    changed = ("observations/pending/one.md",)
    assert curate.worktree_changes(root) == (changed, changed)


def test_an_open_batch_owns_its_edits_but_not_an_edited_observation(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_content(origin=False)
    _observe(root, "one.md")
    _observe(root, "two.md")
    run = _start(capsys, "one.md")
    (root / "knowledge" / "workflow.md").write_text(ARTICLE + "\nMore.\n", encoding="utf-8")
    edited = root / "observations" / "pending" / "two.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "Edited.\n", encoding="utf-8")

    changed, stray = curate.worktree_changes(root)

    assert changed == (
        "knowledge/workflow.md",
        f"observations/batches/{run}.json",
        "observations/pending/two.md",
    )
    assert stray == ("observations/pending/two.md",)
