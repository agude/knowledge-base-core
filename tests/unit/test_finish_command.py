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

from kb import curate_conflicts, curation, lock, remote, secrets
from kb.commands import curate, page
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
        ARTICLE.replace("title: Workflow", "title: Old workflow")
        + "\n[Broken](missing.md)\n[Workflow](workflow.md)\n",
        encoding="utf-8",
    )
    for index in range(6):
        (root / "knowledge" / f"legacy-{index}.md").write_text(
            ARTICLE.replace(
                "title: Workflow", f"title: Legacy workflow {index}\nverified: invalid"
            ),
            encoding="utf-8",
        )
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", "Add a preexisting problem")
    run = _settled(root, capsys)
    (root / "knowledge" / "workflow.md").write_text(ARTICLE + "\nMore detail.\n", encoding="utf-8")

    code, out, err = _run(capsys, "curate", "finish", run, "--no-push")

    assert code == 0, err
    assert "  knowledge/old.md:" in out
    assert "Preexisting (not blocking)" not in out
    assert (
        "Preexisting warnings in unchanged articles: 20 (run kb lint --verbose for details)" in out
    )
    assert "V3:" not in out
    assert len(out.splitlines()) == 4


@pytest.mark.parametrize("action", ["extract", "merge"])
def test_restructure_rolls_back_page_batch(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    root = make_content(origin=False)
    source = root / "knowledge/workflow.md"
    target = root / "knowledge/nested/target.md"
    linking = root / "knowledge/index.md"
    question = root / "questions/open/context.md"
    linking.write_text(
        "---\ntitle: Index\nupdated: 2026-10-20\n---\n# Index\n\n[Fact](workflow.md#1-fact)\n",
        encoding="utf-8",
    )
    question.write_text(
        "---\ntitle: Context\ncontext: knowledge/workflow.md\n---\n# Context\n",
        encoding="utf-8",
    )
    scope = ["knowledge/workflow.md"]
    originals = [source, linking, question]
    if action == "merge":
        target.parent.mkdir()
        target.write_text(ARTICLE.replace("Workflow", "Target"), encoding="utf-8")
        scope.append("knowledge/nested/target.md")
        originals.append(target)
        arguments = [*scope]
    else:
        arguments = ["knowledge/workflow.md#1", "--to", "knowledge/nested/target.md"]
    git(root, "add", "--all")
    git(root, "commit", "-qm", "Prepare structural edit")
    code, output, error = _run(capsys, "curate", "start", "--pages", *scope)
    assert code == 0, error
    run = RUN_RE.search(output)
    assert run is not None
    manifest = curate.batch_path(root, run.group(1))
    before = {path: path.read_bytes() for path in (*originals, manifest)}
    status = git(root, "status", "--porcelain")

    replace = Path.replace
    unlink = Path.unlink

    def refuse_manifest(path: Path, target_path: Path) -> Path:
        if target_path == manifest:
            assert target.is_file()
            assert source.read_bytes() != before[source]
            assert linking.read_bytes() != before[linking]
            raise PermissionError("cannot update manifest")
        return replace(path, target_path)

    def refuse_source(path: Path, missing_ok: bool = False) -> None:
        if path == source:
            assert target.read_bytes() != before[target]
            assert linking.read_bytes() != before[linking]
            assert question.read_bytes() != before[question]
            assert manifest.read_bytes() != before[manifest]
            raise PermissionError("cannot remove source")
        unlink(path, missing_ok=missing_ok)

    if action == "extract":
        monkeypatch.setattr(Path, "replace", refuse_manifest)
    else:
        monkeypatch.setattr(Path, "unlink", refuse_source)

    with pytest.raises(KbError, match="could not apply page edits: cannot"):
        page.run_restructure(action, arguments)

    assert {path: path.read_bytes() for path in before} == before
    assert git(root, "status", "--porcelain") == status
    if action == "extract":
        assert not target.parent.exists()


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
    real_write_scratch = curate._write_scratch_file

    def assert_real_staging() -> None:
        assert set(git(root, "diff", "--cached", "--name-only").splitlines()) == set(paths)

    if failure == "scan":

        def fail_scan(_git_directory: Path, _message: str) -> None:
            assert_real_staging()
            raise OSError("injected message scan failure")

        monkeypatch.setattr(curate, "_scan_message", fail_scan)
    elif failure == "interrupt":

        def interrupt_scan(_git_directory: Path, _message: str) -> None:
            assert_real_staging()
            raise KeyboardInterrupt

        monkeypatch.setattr(curate, "_scan_message", interrupt_scan)
    else:
        scratch_writes = 0

        def fail_commit_message_scratch(git_directory: Path, content: bytes) -> Path:
            nonlocal scratch_writes
            scratch_writes += 1
            if scratch_writes == 2:
                assert_real_staging()
                raise OSError("injected commit message scratch failure")
            return real_write_scratch(git_directory, content)

        monkeypatch.setattr(curate, "_write_scratch_file", fail_commit_message_scratch)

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

    def fail_scan(_git_directory: Path, _message: str) -> None:
        raise OSError("scan failed")

    monkeypatch.setattr(curate, "_scan_message", fail_scan)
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
        assert any(line.startswith("Commit: ") for line in out.splitlines())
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
            f"Resolve the conflict, then run: kb curate finish {run}",
        ),
        (
            remote.Result(errors=("sync: push origin/main failed: refused",)),
            f"Resolve the cause, then run: kb curate finish {run}",
        ),
    ]
    for outcome, expected in outcomes:
        monkeypatch.setattr(remote, "integrate", lambda *_args, value=outcome, **_kw: value)
        code, _, err = _run(capsys, "curate", "finish", run)
        assert code == 1
        assert "Committed locally; not published" in err
        assert expected in err


def test_publication_reports_a_commit_that_origin_already_has(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = make_content()
    run = _settled(root, capsys)
    code, _, err = _run(capsys, "curate", "finish", run, "--no-push")
    assert code == 0, err
    commit = git(root, "rev-parse", "HEAD").strip()
    git(root, "push", "origin", "main")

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


def test_usage_wait_and_wrapped_failures_are_reported(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_content()
    run = _settled(root, capsys)

    assert (
        _run(capsys, "curate", "finish", run, run)[2]
        == "Usage: kb curate finish [RUN] [--no-push]\n"
    )
    code, out, _ = _run(capsys, "curate", "finish", "--help")
    assert code == 0 and out.startswith("Usage: kb curate finish [RUN] [--no-push]\n")
    monkeypatch.setenv("KB_LOCK_WAIT", "soon")
    assert _run(capsys, "curate", "finish", run)[2].startswith("Usage: kb curate finish")
    monkeypatch.delenv("KB_LOCK_WAIT")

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
        curate_conflicts.git_output(tmp_path, "status", message="cannot inspect Git status")
    assert curate._branch(tmp_path) is None
    assert curate._has_origin(tmp_path) is False
    with pytest.raises(KbError, match="curate: cannot compare"):
        curate_conflicts.is_ancestor(tmp_path, "a" * 40, "b" * 40)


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
    source = ARTICLE.replace("Workflow", "Index") + "\nSee [workflow](workflow.md#2-second).\n"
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
    assert "missing local Markdown link anchor '#2-second'" in err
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
    article = root / "knowledge/workflow.md"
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
        f"curate: commit outcome is uncertain for {curate._listing(paths)}; the publication "
        "files and index were preserved; inspect Git status and HEAD before retrying: "
        "HEAD inspection unavailable\n"
    )


@pytest.mark.parametrize(
    "start_args",
    [
        ("--pages", "knowledge/workflow.md"),
        ("--no-sync", "--max-bytes", "100000"),
        ("--max-bytes", "100000"),
    ],
    ids=["pages", "no-sync", "sync"],
)
def test_start_records_the_batch_base_and_upstream_together(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    start_args: tuple[str, ...],
) -> None:
    root = make_content()
    _observe(root, "one.md")
    hook = root / ".git/hooks/reference-transaction"
    hook.write_text(
        '#!/bin/sh\nif test "$1" = prepared; then { echo prepared; cat; } >> .git/transactions; fi\n',
        encoding="utf-8",
    )
    hook.chmod(0o755)
    upstream_before_start = git(root, "rev-parse", "origin/main").strip()

    code, output, error = _run(capsys, "start", *start_args)

    assert code == 0, error
    match = RUN_RE.search(output)
    assert match is not None
    run = match.group(1)
    base = git(root, "rev-parse", "HEAD").strip()
    upstream = base if start_args[0] == "--max-bytes" else upstream_before_start
    refs = _refs(root, run)
    assert git(root, "cat-file", "-t", refs.pop("tracking")).strip() == "blob"
    assert refs == {"base": base, "upstream": upstream}
    recorded = (root / ".git/transactions").read_text(encoding="utf-8")
    expected = [
        f"{'0' * len(base)} {commit} refs/kb/curate/{run}/{kind}"
        for kind, commit in (("base", base), ("upstream", upstream))
    ]
    assert "\n".join(("prepared", *expected)) in recorded


def _refs(root: Path, run: str) -> dict[str, str]:
    refs = git(
        root, "for-each-ref", "--format=%(refname:short) %(objectname)", f"refs/kb/curate/{run}"
    )
    return {name.rsplit("/", 1)[-1]: commit for name, commit in map(str.split, refs.splitlines())}


def _start_page(root: Path, capsys: pytest.CaptureFixture[str], path: str) -> str:
    code, output, error = _run(capsys, "start", "--pages", path)
    assert code == 0, error
    match = RUN_RE.search(output)
    assert match is not None
    page = root / path
    page.write_text(
        page.read_text().replace("A durable fact.", "A curated fact."), encoding="utf-8"
    )
    return match.group(1)


def _writer(root: Path) -> Path:
    writer = root.parent / "writer"
    git(root.parent, "clone", "-q", str(root.parent / "origin.git"), str(writer))
    return writer


def _commit_page(root: Path, path: str, body: str, subject: str) -> str:
    if path != "knowledge/workflow.md":
        body = body.replace("Workflow", Path(path).stem.title())
    (root / path).write_text(body, encoding="utf-8")
    git(root, "add", "--", path)
    git(root, "commit", "-qm", subject)
    return git(root, "rev-parse", "HEAD").strip()


@pytest.mark.parametrize("committed", [False, True], ids=["open", "committed"])
@pytest.mark.parametrize("same_page", [False, True], ids=["other-page", "same-page"])
def test_rewrite_recovery_keeps_unpushed_hand_commit_and_drops_rewritten_edit(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    committed: bool,
    same_page: bool,
) -> None:
    root = make_content()
    writer = _writer(root)
    initial = git(writer, "rev-parse", "HEAD").strip()
    page = "knowledge/workflow.md"
    mistaken_page = page if same_page else "knowledge/mistake.md"
    mistaken = _commit_page(
        writer, mistaken_page, ARTICLE + "\nMistaken upstream edit.\n", "Mistake"
    )
    git(writer, "push", "-q", "origin", "main")
    git(root, "pull", "--ff-only")
    hand = _commit_page(root, "knowledge/hand.md", ARTICLE + "\nUnpushed hand edit.\n", "Hand edit")
    code, output, error = _run(capsys, "start", "--pages", page)
    assert code == 0, error
    match = RUN_RE.search(output)
    assert match is not None
    run = match.group(1)
    content = root / page
    content.write_text(content.read_text().replace("A durable fact.", "A curated fact."))
    if committed:
        code, _, error = _run(capsys, "finish", run, "--no-push")
        assert code == 0, error
    git(writer, "reset", "--hard", initial)
    rewritten = _commit_page(writer, "knowledge/replacement.md", ARTICLE, "Rewrite upstream")
    git(writer, "push", "-q", "--force", "origin", "main")

    refused, _, error = _run(capsys, "finish", run)
    assert refused == 1
    assert f"kb curate rebase {run} {rewritten}" in error
    replay = ("rebase", run, rewritten, "--keep", hand)
    code, _, error = _run(capsys, *replay)
    if same_page:
        assert code == 1
        assert "git rebase --continue" in error
        content.write_text(ARTICLE.replace("A durable fact.", "A curated fact."))
        git(root, "add", "--", page)
        git(root, "-c", "core.editor=true", "rebase", "--continue")
        code, _, error = _run(capsys, *replay)
    assert code == 0, error
    refs = _refs(root, run)
    assert refs.pop("tracking")
    assert refs == {
        "base": rewritten,
        "upstream": rewritten,
        "reviewed": rewritten,
        "keep": git(root, "rev-parse", "HEAD^").strip(),
    }
    code, _, error = _run(capsys, "finish", run)

    assert code == 0, error
    git(writer, "pull", "--ff-only")
    assert mistaken not in git(writer, "rev-list", "HEAD").splitlines()
    assert "Mistake" not in git(writer, "log", "--format=%s")
    assert "Mistaken upstream edit" not in (writer / page).read_text()
    assert not (writer / "knowledge/mistake.md").exists()
    assert "Unpushed hand edit." in (writer / "knowledge/hand.md").read_text()
    assert "A curated fact." in (writer / page).read_text()


@pytest.mark.parametrize("second_state", ["open", "committed", "overlap"])
def test_finish_checks_and_publishes_legacy_batches_together(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    second_state: str,
) -> None:
    root = make_content()
    first_page, second_page = "knowledge/workflow.md", "knowledge/second.md"
    _commit_page(root, second_page, ARTICLE, "Add second page")
    git(root, "push", "-q", "origin", "main")
    writer = _writer(root)
    first = _start_page(root, capsys, first_page)
    code, _, error = _run(capsys, "finish", first, "--no-push")
    assert code == 0, error
    git(root, "update-ref", "-d", "refs/remotes/origin/main")
    for kind in ("base", "upstream"):
        git(root, "update-ref", "-d", f"refs/kb/curate/{first}/{kind}")
    second = _start_page(root, capsys, second_page)
    if second_state == "open":
        git(root, "fetch", "origin")
        code, _, error = _run(capsys, "finish", second)
        assert code == 1
        assert f"kb curate finish {second} --no-push" in error
    code, _, error = _run(capsys, "finish", second, "--no-push")
    assert code == 0, error

    if second_state == "overlap":
        hand = _commit_page(writer, second_page, ARTICLE + "\nUpstream hand edit.\n", "Hand edit")
        git(writer, "push", "-q", "origin", "main")
        code, _, error = _run(capsys, "finish", first)
        assert code == 1
        assert f"kb curate rebase {second} {hand}" in error
        assert git(writer, "rev-parse", "HEAD").strip() == hand
        code, _, error = _run(capsys, "rebase", second, hand)
        assert code == 1
        assert "git rebase --continue" in error
        reviewed = (writer / second_page).read_text()
        (root / second_page).write_text(reviewed.replace("A durable fact.", "A curated fact."))
        git(root, "add", "--", second_page)
        git(root, "-c", "core.editor=true", "rebase", "--continue")
        code, _, error = _run(capsys, "rebase", second, hand)
        assert code == 0, error

    code, _, error = _run(capsys, "finish", first)

    assert code == 0, error
    git(writer, "pull", "--ff-only")
    for path in (first_page, second_page):
        assert "A curated fact." in (writer / path).read_text()
    if second_state == "overlap":
        assert "Upstream hand edit." in (writer / second_page).read_text()
    assert _refs(root, first) == _refs(root, second) == {}


@pytest.mark.parametrize("hook_commit", [False, True], ids=["plain", "hook-commit"])
def test_push_rejection_keeps_checked_rebase_and_hook_commit(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    hook_commit: bool,
) -> None:
    root = make_content()
    writer = _writer(root)
    run = _start_page(root, capsys, "knowledge/workflow.md")
    tracking = _refs(root, run)["tracking"]
    code, _, error = _run(capsys, "finish", run, "--no-push")
    assert code == 0, error
    upstream = _commit_page(writer, "knowledge/upstream.md", ARTICLE, "Upstream hand edit")
    git(writer, "push", "-q", "origin", "main")
    hooks = root / ".git/hooks"
    reject = hooks / "pre-push"
    reject.write_text(
        '#!/bin/sh\ngit rev-parse "refs/kb/curate/' + run + '/base" > .git/push-base\nexit 1\n',
        encoding="utf-8",
    )
    reject.chmod(0o755)
    if hook_commit:
        hook = hooks / "post-rewrite"
        hook.write_text(
            "#!/bin/sh\nprintf 'hook\\n' > hook.txt\ngit add hook.txt\ngit commit -qm 'Hook commit'\n",
            encoding="utf-8",
        )
        hook.chmod(0o755)

    code, _, error = _run(capsys, "finish", run)

    assert code == 1
    assert "push origin/main failed" in error
    assert _refs(root, run) == {"base": upstream, "upstream": upstream, "tracking": tracking}
    assert (root / ".git/push-base").read_text().strip() == upstream
    git(root, "merge-base", "--is-ancestor", upstream, "HEAD")
    saved_head = git(root, "rev-parse", "HEAD").strip()
    if hook_commit:
        assert git(root, "log", "-1", "--format=%s").strip() == "Hook commit"
    reject.unlink()

    code, _, error = _run(capsys, "finish", run)

    assert code == 0, error
    assert git(root, "rev-parse", "origin/main").strip() == saved_head
    assert _refs(root, run) == {}


@pytest.mark.parametrize("ref_state", ["paired", "missing-upstream", "missing-after-fetch"])
def test_reviewed_batch_refuses_upstream_rewind(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str], ref_state: str
) -> None:
    root = make_content()
    writer = _writer(root)
    initial = git(writer, "rev-parse", "HEAD").strip()
    run = _start_page(root, capsys, "knowledge/workflow.md")
    upstream = _commit_page(writer, "knowledge/upstream.md", ARTICLE, "Upstream hand edit")
    git(writer, "push", "-q", "origin", "main")
    git(root, "fetch", "origin")
    code, _, error = _run(capsys, "rebase", run, upstream)
    assert code == 0, error
    if ref_state != "paired":
        git(root, "update-ref", "-d", f"refs/kb/curate/{run}/upstream")
    git(writer, "push", "-q", "--force", "origin", f"{initial}:refs/heads/main")
    if ref_state == "missing-after-fetch":
        git(root, "fetch", "origin")

    for _ in range(2):
        code, _, error = _run(capsys, "finish", run)
        assert code == 1
        assert "was rewritten" in error
    code, _, error = _run(capsys, "rebase", run, initial)
    assert code == 0, error
    code, _, error = _run(capsys, "finish", run)
    assert code == 0, error
    assert "Upstream hand edit" not in git(root, "log", "--format=%s", "origin/main")


@pytest.mark.parametrize("ref_state", ["no-refs", "no-tracking-at-start", "reflog-off"])
def test_rewind_after_another_fetch_refuses_a_batch_without_an_upstream_ref(
    make_content: Callable[..., Path], capsys: pytest.CaptureFixture[str], ref_state: str
) -> None:
    root = make_content()
    writer = _writer(root)
    initial = git(writer, "rev-parse", "HEAD").strip()
    page = "knowledge/workflow.md"
    _commit_page(writer, page, ARTICLE + "\nMistaken hand edit.\n", "Mistake")
    git(writer, "push", "-q", "origin", "main")
    if ref_state == "reflog-off":
        git(root, "config", "core.logAllRefUpdates", "false")
    git(root, "pull", "-q", "--ff-only")
    if ref_state == "no-tracking-at-start":
        git(root, "update-ref", "-d", "refs/remotes/origin/main")
    run = _start_page(root, capsys, page)
    code, _, error = _run(capsys, "finish", run, "--no-push")
    assert code == 0, error
    if ref_state == "no-refs":
        git(root, "update-ref", "-d", f"refs/kb/curate/{run}/base")
    git(root, "update-ref", "-d", f"refs/kb/curate/{run}/upstream")
    git(writer, "reset", "-q", "--hard", initial)
    _commit_page(writer, "knowledge/replacement.md", ARTICLE, "Rewrite upstream")
    git(writer, "push", "-q", "--force", "origin", "main")
    git(root, "fetch", "-q", "origin")
    if ref_state == "reflog-off":
        git(root, "reflog", "expire", "--expire=now", "--all")

    for _ in range(2):
        code, _, error = _run(capsys, "finish", run)
        assert code == 1
        assert "was rewritten" in error
    git(writer, "pull", "-q", "--ff-only")
    assert "Mistaken hand edit." not in (writer / page).read_text()


def test_rebase_without_origin_releases_review_refs(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = make_content(origin=False)
    run = _start_page(root, capsys, "knowledge/workflow.md")
    base = git(root, "rev-parse", "HEAD").strip()
    assert _refs(root, run) == {"base": base}

    code, _, error = _run(capsys, "rebase", run, base)

    assert code == 0, error
    assert _refs(root, run) == {}
    code, output, error = _run(capsys, "finish", run)
    assert code == 0, error
    assert "Already published" in output


@pytest.mark.parametrize("abort", [False, True], ids=["continue", "abort"])
def test_conflicted_rewrite_records_review_when_rebase_command_retries(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
    abort: bool,
) -> None:
    root = make_content()
    writer = _writer(root)
    page = "knowledge/workflow.md"
    original = git(writer, "rev-parse", "HEAD").strip()
    mistaken = _commit_page(
        writer, page, ARTICLE.replace("A durable fact.", "Mistaken hand edit."), "Upstream mistake"
    )
    git(writer, "push", "-q", "origin", "main")
    git(root, "pull", "--ff-only")
    run = _start_page(root, capsys, page)
    prior_refs = _refs(root, run)
    (root / page).write_text(ARTICLE.replace("A durable fact.", "Curated resolution."))
    git(writer, "push", "-q", "--force", "origin", f"{original}:refs/heads/main")

    code, _, error = _run(capsys, "finish", run)
    assert code == 1
    assert f"kb curate rebase {run} {original}" in error
    code, _, error = _run(capsys, "rebase", run, original)
    assert code == 1
    assert "git rebase --continue" in error
    assert f"kb curate rebase {run} {original}" in error
    stopped_refs = _refs(root, run)
    assert stopped_refs.pop("pending")
    assert stopped_refs == prior_refs
    assert prior_refs["base"] == prior_refs["upstream"] == mistaken
    assert not (root / ".git/kb-curate-review").exists()

    if abort:
        git(root, "rebase", "--abort")
        code, _, error = _run(capsys, "finish", run)
        assert code == 1
        assert f"kb curate rebase {run} {original}" in error
        assert git(root, "rev-parse", "origin/main").strip() == original
        aborted_refs = _refs(root, run)
        assert aborted_refs.pop("pending")
        assert aborted_refs == prior_refs
        code, _, error = _run(capsys, "rebase", run, original)
        assert code == 1
        assert "git rebase --continue" in error

    (root / page).write_text(ARTICLE + "\nCurated resolution after review.\n")
    git(root, "add", "--", page)
    git(root, "-c", "core.editor=true", "rebase", "--continue")
    code, output, error = _run(capsys, "rebase", run, original)
    assert code == 0, error
    assert f"Batch base: {original}" in output
    assert _refs(root, run) == {
        "base": original,
        "upstream": original,
        "tracking": prior_refs["tracking"],
        "reviewed": original,
        "keep": original,
    }
    code, _, error = _run(capsys, "finish", run)

    assert code == 0, error
    assert "Upstream mistake" not in git(root, "log", "--format=%s", "origin/main")
    assert "Curated resolution after review." in git(root, "show", f"origin/main:{page}")


def test_push_refuses_a_rewind_after_the_upstream_check(
    make_content: Callable[..., Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = make_content()
    writer = _writer(root)
    original = git(writer, "rev-parse", "HEAD").strip()
    run = _start_page(root, capsys, "knowledge/workflow.md")
    tracking = _refs(root, run)["tracking"]
    upstream = _commit_page(writer, "knowledge/upstream.md", ARTICLE, "Upstream hand edit")
    git(writer, "push", "-q", "origin", "main")
    hook = root / ".git/hooks/post-rewrite"
    hook.write_text(
        "#!/bin/sh\n"
        f"git --git-dir=../origin.git update-ref refs/heads/main {original} {upstream}\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)

    code, _, error = _run(capsys, "finish", run)

    assert code == 1
    assert "push origin/main failed" in error
    assert git(writer, "ls-remote", "origin", "refs/heads/main").split()[0] == original
    assert _refs(root, run) == {"base": upstream, "upstream": upstream, "tracking": tracking}
    hook.unlink()
    code, _, error = _run(capsys, "finish", run)
    assert code == 1
    assert f"kb curate rebase {run} {original}" in error
    code, _, error = _run(capsys, "rebase", run, original)
    assert code == 0, error
    code, _, error = _run(capsys, "finish", run)
    assert code == 0, error
    assert "Upstream hand edit" not in git(root, "log", "--format=%s", "origin/main")
