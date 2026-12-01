"""Rollback and cleanup behavior for kb resolve."""

import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from kb import git, lock, secrets
from kb.commands import curate, resolve
from kb.context import Context
from kb.errors import KbError

from . import git_fakes

OPEN = "questions/open/question.md"
RESOLVED = "questions/resolved/question.md"
ORIGINAL = b"---\ntitle: Old\n---\n\nQuestion.\n"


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
    monkeypatch.setattr(curate, "has_open_batch", lambda _root: batch_open)
    fake = git_fakes.install(monkeypatch)

    def check_lock(root: Path, words: tuple[str, ...]) -> None:
        if words[:2] == ("--literal-pathspecs", "commit"):
            backend = lock.default_backend(sys.platform)
            with pytest.raises(lock.LockBusy), lock.write_lock(root / ".git", 0, backend):
                pytest.fail("resolve released the writer lock before committing")

    fake.responders.append(check_lock)
    context = Context(content, date(2026, 10, 26))
    before = git.run(content, "rev-parse", "HEAD").stdout

    assert resolve._resolve(context, OPEN, "Retired.", None, True, 0) == OPEN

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
        ("commit", git_fakes.completed(1, stderr="injected")),
        ("commit", KeyboardInterrupt()),
    ],
)
def test_resolution_restores_question_and_index_on_git_failure(
    content: Path, monkeypatch: pytest.MonkeyPatch, step: str, failure: git_fakes.Result
) -> None:
    fake = git_fakes.install(monkeypatch)
    fake.on(("--literal-pathspecs", step), failure)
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


def test_resolution_preserves_a_commit_that_git_reported_as_failed(
    content: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = git_fakes.install(monkeypatch)

    def report_error(root: Path, words: tuple[str, ...]) -> git_fakes.Result | None:
        if words[:2] != ("--literal-pathspecs", "commit"):
            return None
        actual = fake.real_run(root, *words)
        assert actual.returncode == 0, actual.stderr
        return git_fakes.completed(1, stderr="injected after commit")

    fake.responders.append(report_error)
    context = Context(content, date(2026, 10, 26))
    before = git.run(content, "rev-parse", "HEAD").stdout

    assert resolve._resolve(context, OPEN, "Retired.", None, True, 0) == OPEN

    assert "committed, but Git reported an error: injected after commit" in capsys.readouterr().err
    assert git.run(content, "rev-parse", "HEAD^").stdout == before
    assert git.run(content, "status", "--porcelain").stdout == ""
    assert not (content / OPEN).exists()
    assert (content / RESOLVED).is_file()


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

    assert result == "questions/open/question.md"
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
