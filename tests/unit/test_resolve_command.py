"""Rollback and cleanup behavior for kb resolve."""

import os
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from kb import curation, git, lock, secrets
from kb.commands import curate, resolve
from kb.context import Context
from kb.errors import KbError

from . import git_fakes

OPEN = "questions/open/question.md"
RESOLVED = "questions/resolved/question.md"
ORIGINAL = b"---\ntitle: Old\n---\n\nQuestion.\n"
RUN = "20261028T120000-a1b2c3d4"


@pytest.fixture
def content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test Author")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "author@example.invalid")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    root = tmp_path / "content"
    source = root / OPEN
    source.parent.mkdir(parents=True)
    source.write_bytes(ORIGINAL)
    for words in (("init", "-q"), ("add", "--", OPEN), ("commit", "-qm", "Add question")):
        result = git.run(root, *words)
        assert result.returncode == 0, result.stderr
    return root


@pytest.mark.parametrize("batch_open", [False, True])
def test_resolution_commits_under_the_writer_lock_only_outside_a_batch(
    content: Path, monkeypatch: pytest.MonkeyPatch, batch_open: bool
) -> None:
    run_id = RUN if batch_open else None
    member = curation.make_member("item.md", b"Observation.")
    batch = curation.make_batch(RUN, datetime(2026, 10, 28, tzinfo=UTC), 20, (member,))
    monkeypatch.setattr(curate, "read_open_batch", lambda _root: batch if batch_open else None)
    fake = git_fakes.install(monkeypatch)

    def check_lock(root: Path, words: tuple[str, ...]) -> None:
        if words[:2] == ("--literal-pathspecs", "commit"):
            backend = lock.default_backend(sys.platform)
            with pytest.raises(lock.LockBusy), lock.write_lock(root / ".git", 0, backend):
                pytest.fail("resolve released the writer lock before committing")

    fake.responders.append(check_lock)
    context = Context(content, date(2026, 10, 26))
    before = git.run(content, "rev-parse", "HEAD").stdout

    assert resolve._resolve(context, OPEN, "Retired.", None, True, 0) == (OPEN, run_id)

    assert not (content / OPEN).exists()
    assert (content / RESOLVED).is_file()
    assert (git.run(content, "rev-parse", "HEAD").stdout == before) == batch_open
    assert git.run(content, "diff", "--cached", "--name-only").stdout == ""
    if not batch_open:
        assert git.run(content, "status", "--porcelain").stdout == ""


@pytest.mark.parametrize(
    ("step", "failure"),
    [
        ("add", git_fakes.completed(1, stderr="injected")),
        ("write-tree", git_fakes.completed(1, stderr="injected")),
        ("commit", git_fakes.completed(1, stderr="injected")),
        ("commit", KeyboardInterrupt()),
    ],
)
def test_resolution_restores_question_and_index_on_git_failure(
    content: Path, monkeypatch: pytest.MonkeyPatch, step: str, failure: git_fakes.Result
) -> None:
    fake = git_fakes.install(monkeypatch)
    prefix = ("write-tree",) if step == "write-tree" else ("--literal-pathspecs", step)
    fake.on(prefix, failure)
    context = Context(content, date(2026, 10, 26))
    before = git.run(content, "rev-parse", "HEAD").stdout
    edited = ORIGINAL + b"Unsaved question edit.\n"
    (content / OPEN).write_bytes(edited)

    with pytest.raises(KeyboardInterrupt if isinstance(failure, KeyboardInterrupt) else KbError):
        resolve._resolve(context, OPEN, "Retired.", None, True, 0)

    assert (content / OPEN).read_bytes() == edited
    assert not (content / RESOLVED).exists()
    assert git.run(content, "rev-parse", "HEAD").stdout == before
    assert git.run(content, "status", "--porcelain").stdout == f" M {OPEN}\n"
    assert list((content / ".git" / "kb-tmp").iterdir()) == []
    assert (
        fake.calls.count(
            ("--literal-pathspecs", "diff", "--cached", "--quiet", "--", OPEN, RESOLVED)
        )
        == 1
    )
    assert any(words[:2] == ("--literal-pathspecs", "reset") for words in fake.calls)


@pytest.mark.parametrize("after_attempt", [False, True])
def test_resolution_preserves_state_when_head_cannot_be_read(
    content: Path, monkeypatch: pytest.MonkeyPatch, after_attempt: bool
) -> None:
    fake = git_fakes.install(monkeypatch)
    context = Context(content, date(2026, 10, 26))
    before = git.run(content, "rev-parse", "HEAD").stdout
    reads = 0

    def fail_head(root: Path, words: tuple[str, ...]) -> git_fakes.Result | None:
        nonlocal reads
        if words != ("rev-parse", "--verify", "HEAD"):
            return None
        reads += 1
        if reads == (2 if after_attempt else 1):
            return git_fakes.completed(128, stderr="injected HEAD error")
        return None

    fake.responders.append(fail_head)
    fake.on(("--literal-pathspecs", "commit"), git_fakes.completed(1, stderr="commit rejected"))
    expected = "commit outcome is uncertain" if after_attempt else "cannot save commit state"

    with pytest.raises(KbError, match=f"{expected}.*injected HEAD error"):
        resolve._resolve(context, OPEN, "Retired.", None, True, 0)

    assert git.run(content, "rev-parse", "HEAD").stdout == before
    if after_attempt:
        assert not (content / OPEN).exists()
        assert (content / RESOLVED).is_file()
        assert git.run(content, "diff", "--cached", "--name-only").stdout
    else:
        assert (content / OPEN).read_bytes() == ORIGINAL
        assert not (content / RESOLVED).exists()
        assert git.run(content, "status", "--porcelain").stdout == ""


@pytest.mark.parametrize(
    "failure", [git_fakes.completed(1, stderr="index locked"), OSError("index locked")]
)
def test_resolution_reports_rollback_failure_with_original_cause(
    content: Path, monkeypatch: pytest.MonkeyPatch, failure: git_fakes.Result
) -> None:
    fake = git_fakes.install(monkeypatch)
    original_error = OSError("commit rejected")
    fake.on(("--literal-pathspecs", "commit"), original_error)
    fake.on(("--literal-pathspecs", "reset"), failure)
    context = Context(content, date(2026, 10, 26))
    before = git.run(content, "rev-parse", "HEAD").stdout

    with pytest.raises(KbError, match=r"rollback failed.*index locked") as caught:
        resolve._resolve(context, OPEN, "Retired.", None, True, 0)

    assert caught.value.__cause__ is original_error
    assert git.run(content, "rev-parse", "HEAD").stdout == before
    assert not (content / OPEN).exists()
    assert (content / RESOLVED).is_file()
    assert git.run(content, "diff", "--cached", "--name-status", "--no-renames").stdout == (
        f"D\t{OPEN}\nA\t{RESOLVED}\n"
    )


@pytest.mark.parametrize(
    ("change", "detail"),
    [
        ("commit", "the new commit differs from the staged resolution"),
        ("index", "the index differs from the committed resolution"),
        ("source", "the open question still exists"),
        ("worktree", "the worktree differs from the committed resolution"),
    ],
)
def test_resolution_preserves_state_when_the_commit_cannot_be_proven(
    content: Path, monkeypatch: pytest.MonkeyPatch, change: str, detail: str
) -> None:
    fake = git_fakes.install(monkeypatch)
    original_error = OSError("injected after commit")
    different = b"A different resolution.\n"

    def change_resolution(root: Path, words: tuple[str, ...]) -> git_fakes.Result | None:
        if words[:2] != ("--literal-pathspecs", "commit"):
            return None
        if change == "commit":
            (root / RESOLVED).write_bytes(different)
        actual = fake.real_run(root, *words)
        assert actual.returncode == 0, actual.stderr
        if change == "source":
            (root / OPEN).write_bytes(ORIGINAL)
        if change in {"index", "worktree"}:
            (root / RESOLVED).write_bytes(different)
        if change == "index":
            assert fake.real_run(root, "add", "--", RESOLVED).returncode == 0
        return original_error

    fake.responders.append(change_resolution)
    context = Context(content, date(2026, 10, 26))
    before = git.run(content, "rev-parse", "HEAD").stdout

    with pytest.raises(KbError, match=f"commit outcome is uncertain.*{detail}") as caught:
        resolve._resolve(context, OPEN, "Retired.", None, True, 0)

    assert caught.value.__cause__ is original_error
    assert git.run(content, "rev-parse", "HEAD^").stdout == before
    assert (content / OPEN).exists() == (change == "source")
    assert (content / RESOLVED).is_file()
    if change != "source":
        assert (content / RESOLVED).read_bytes() == different
    if change == "index":
        assert git.run(content, "show", f":{RESOLVED}").stdout == different.decode()


@pytest.mark.parametrize("reported_error", [False, True])
def test_resolution_preserves_a_commit_that_git_reported_as_failed(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reported_error: bool,
) -> None:
    fake = git_fakes.install(monkeypatch)
    original_error = OSError("injected after commit")
    if not reported_error:
        # Exercise proof for an untracked question with a non-ASCII filename.
        source = "questions/open/café.md"
        (content / OPEN).rename(content / source)
    else:
        source = OPEN
    target = source.replace("questions/open/", "questions/resolved/")

    def report_error(root: Path, words: tuple[str, ...]) -> git_fakes.Result | None:
        if words[:2] != ("--literal-pathspecs", "commit"):
            return None
        actual = fake.real_run(root, *words)
        assert actual.returncode == 0, actual.stderr
        if reported_error:
            return git_fakes.completed(1, stderr="injected after commit")
        return original_error

    fake.responders.append(report_error)
    context = Context(content, date(2026, 10, 26))
    before = git.run(content, "rev-parse", "HEAD").stdout

    if reported_error:
        assert resolve._resolve(context, source, "Retired.", None, True, 0) == (source, None)
        assert (
            "committed, but Git reported an error: injected after commit" in capsys.readouterr().err
        )
    else:
        with pytest.raises(OSError, match="injected after commit") as caught:
            resolve._resolve(context, source, "Retired.", None, True, 0)
        assert caught.value is original_error
        assert capsys.readouterr().err == ""

    assert git.run(content, "rev-parse", "HEAD^").stdout == before
    assert git.run(content, "status", "--porcelain").stdout == (
        "" if reported_error else f" D {OPEN}\n"
    )
    assert not (content / source).exists()
    assert (content / target).is_file()


def test_resolution_refuses_to_replace_a_staged_question(content: Path) -> None:
    edited = ORIGINAL + b"Staged edit.\n"
    (content / OPEN).write_bytes(edited)
    assert git.run(content, "add", "--", OPEN).returncode == 0
    context = Context(content, date(2026, 10, 26))

    with pytest.raises(KbError, match="question paths have staged changes"):
        resolve._resolve(context, OPEN, "Retired.", None, True, 0)

    assert (content / OPEN).read_bytes() == edited
    assert not (content / RESOLVED).exists()
    assert git.run(content, "status", "--porcelain").stdout == f"M  {OPEN}\n"


@pytest.mark.parametrize("failure", [OSError("injected"), KeyboardInterrupt()])
def test_failure_after_publication_restores_open_question_and_releases_locks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
) -> None:
    root = tmp_path / "content"
    git = root / ".git"
    source = root / "questions" / "open" / "question.md"
    source.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    original = b"---\ntitle: Old\n---\n\nQuestion.\n"
    source.write_bytes(original)
    original_unlink = Path.unlink
    interrupted = False

    def unlink(path: Path, *, missing_ok: bool = False) -> None:
        nonlocal interrupted
        if path == source and not interrupted:
            interrupted = True
            original_unlink(path, missing_ok=missing_ok)
            raise failure
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    context = Context(root=root, today=date(2026, 10, 26))

    with pytest.raises(type(failure), match="injected" if isinstance(failure, OSError) else None):
        resolve._resolve(context, "questions/open/question.md", "Retired.", None, True, 0)

    assert source.read_bytes() == original
    assert not (root / "questions" / "resolved" / "question.md").exists()
    assert list((git / "kb-tmp").iterdir()) == []

    fd = os.open(git / lock.KERNEL_LOCK, os.O_RDWR)
    backend = lock.default_backend(sys.platform)
    try:
        assert backend.try_lock(fd)
        backend.unlock(fd)
    finally:
        os.close(fd)


def test_resolution_scans_in_common_scratch_before_publication(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git_directory = content / ".git"
    context = Context(content, date(2026, 10, 26))
    seen: list[Path] = []
    original_findings = secrets.findings

    def track_scan(directory: Path, text: str) -> list[tuple[str, int]]:
        seen.append(directory)
        return original_findings(directory, text)

    monkeypatch.setattr(secrets, "findings", track_scan)

    result = resolve._resolve(context, "questions/open/question.md", "Retired.", None, True, 0)

    assert result == ("questions/open/question.md", None)
    assert seen == [git_directory / "kb-tmp"]
    assert not (content / OPEN).exists()
    assert (content / RESOLVED).exists()
    assert list((git_directory / "kb-tmp").iterdir()) == []


@pytest.mark.parametrize("occupied_kind", ["race", "dangling"])
def test_resolution_publication_preserves_an_occupied_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, occupied_kind: str
) -> None:
    if occupied_kind == "dangling" and os.name == "nt":
        pytest.skip("symbolic links need privilege")
    root = tmp_path / "content"
    git = root / ".git"
    source = root / "questions" / "open" / "question.md"
    target = root / "questions" / "resolved" / "question.md"
    source.parent.mkdir(parents=True)
    target.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    original = b"---\ntitle: Old\n---\n\nQuestion.\n"
    source.write_bytes(original)
    marker_directory = git / "kb-tmp"
    marker_directory.mkdir()
    marker = marker_directory / "other-operation.tmp"
    marker.write_bytes(b"keep")
    if occupied_kind == "dangling":
        target.symlink_to(target.parent / "missing.md")
    else:
        original_exists = Path.exists
        inserted = False

        def create_competing_resolution(path: Path) -> bool:
            nonlocal inserted
            exists = original_exists(path)
            if path == target and not exists and not inserted:
                target.write_bytes(b"concurrent resolution")
                inserted = True
            return exists

        monkeypatch.setattr(Path, "exists", create_competing_resolution)

    with pytest.raises(KbError, match="resolved copy already exists"):
        resolve._publish(
            root,
            git,
            source,
            target,
            original,
            b"rendered resolution",
            0o600,
        )

    assert source.read_bytes() == original
    if occupied_kind == "dangling":
        assert target.is_symlink()
        assert not target.exists()
    else:
        assert target.read_bytes() == b"concurrent resolution"
    assert sorted(path.name for path in marker_directory.iterdir()) == [marker.name]
    assert marker.read_bytes() == b"keep"
