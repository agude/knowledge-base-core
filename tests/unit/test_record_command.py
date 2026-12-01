"""Record intake, naming, and supersession with isolated content repositories."""

import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kb import articles, lock, model, secrets
from kb import git as git_module
from kb.commands import curate, page, record
from kb.errors import KbError

from .test_hook import ARTICLE, git, repo
from .test_source_records import RECORD

DATE = "2026-10-26"
OLD = "sources/old.md"
NEW = "sources/new.md"


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    content = repo(tmp_path / "content", {"knowledge/a.md": ARTICLE.encode(), OLD: RECORD.encode()})
    monkeypatch.setenv("KB_CONTENT", str(content))
    monkeypatch.setenv("KB_TODAY", DATE)
    monkeypatch.setenv("KB_NOW", DATE + "T12:00:00Z")
    return content


def start_batch() -> None:
    assert curate.run(["start", "--pages", "knowledge/a.md"]) == 0


def add_words(*, title: str = "Research", date: str = DATE, origin: str = "Notes") -> list[str]:
    return ["add", "--title", title, "--date", date, "--origin", origin]


def stdin(monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(data)))


def test_add_checks_the_batch_before_reading_stdin(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Unreadable:
        def read(self, _size: int) -> bytes:
            pytest.fail("read stdin before checking the batch")

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=Unreadable()))
    with pytest.raises(KbError, match="start a batch"):
        record.run(add_words())
    assert sorted((root / "sources").iterdir()) == [root / OLD]


def test_add_scans_metadata_and_body_before_locking(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_batch()
    stdin(monkeypatch, b"Intro.\r\n\r\nDetails.\r\n")
    steps: list[tuple[str, str]] = []
    real_lock = lock.write_lock

    def findings(directory: Path, text: str) -> list[tuple[str, int]]:
        assert directory == root / ".git/kb-tmp"
        steps.append(("scan", text))
        return []

    @contextmanager
    def write_lock(directory: Path, wait: int, backend: lock.Backend) -> Iterator[None]:
        steps.append(("lock", ""))
        with real_lock(directory, wait, backend):
            yield

    monkeypatch.setattr(secrets, "findings", findings)
    monkeypatch.setattr(lock, "write_lock", write_lock)

    assert record.run(add_words(title=" Research ")) == 0
    assert steps == [
        ("scan", f"Research\n{DATE}\nNotes\n"),
        ("scan", "Intro.\n\nDetails.\n"),
        ("lock", ""),
    ]
    text = (root / f"sources/{DATE}-research.md").read_text(encoding="utf-8")
    assert model.parse_front_matter("", text).scalar("title") == "Research"


@pytest.mark.parametrize("via_file", [False, True])
@pytest.mark.parametrize("extra_bytes", [0, 1])
def test_body_cap_is_measured_in_bytes(
    root: Path, monkeypatch: pytest.MonkeyPatch, via_file: bool, extra_bytes: int
) -> None:
    body = "é".encode() * (record.BODY_LIMIT // 2) + b"x" * extra_bytes
    if via_file:
        path = root.parent / "body.txt"
        path.write_bytes(body)
        file_word = str(path)
    else:
        stdin(monkeypatch, body)
        file_word = "-"
    if extra_bytes:
        with pytest.raises(KbError, match="2 MB limit"):
            record._read_body(file_word)
    else:
        assert len(record._read_body(file_word).encode()) == record.BODY_LIMIT


@pytest.mark.parametrize(
    ("origin", "body", "message"),
    [
        ("", b"Body.", "--origin must not be blank"),
        (" \t ", b"Body.", "--origin must not be blank"),
        ("First\nSecond", b"Body.", "--origin must be one line"),
        ("First\rSecond", b"Body.", "--origin must be one line"),
        ("Notes", b"", "body must not be blank"),
        ("Notes", b" \r\n\t", "body must not be blank"),
        ("Notes", b"\xff", "input is not UTF-8"),
    ],
)
def test_add_reports_the_invalid_argument(
    root: Path, monkeypatch: pytest.MonkeyPatch, origin: str, body: bytes, message: str
) -> None:
    start_batch()
    stdin(monkeypatch, body)
    with pytest.raises(KbError, match=message):
        record.run(add_words(origin=origin))
    assert sorted((root / "sources").iterdir()) == [root / OLD]


@pytest.mark.parametrize(
    ("date", "message"),
    [
        ("2026-10-25", None),
        ("2026-10-26", None),
        ("2026-10-27", None),
        ("2026-10-28", "one day"),
        ("2026-02-30", "valid YYYY-MM-DD"),
    ],
)
def test_add_limits_dates_to_tomorrow(
    root: Path, monkeypatch: pytest.MonkeyPatch, date: str, message: str | None
) -> None:
    start_batch()
    stdin(monkeypatch, b"Body.")
    if message is None:
        assert record.run(add_words(date=date)) == 0
        assert (root / f"sources/{date}-research.md").is_file()
    else:
        with pytest.raises(KbError, match=message):
            record.run(add_words(date=date))


@pytest.mark.parametrize(
    ("title", "override", "existing", "result"),
    [
        ("Cafe\u0301", None, (), "café"),
        ("Cafe\u0301", None, ("café",), "café-2"),
        ("Café", None, ("café", "café-2"), "café-3"),
        ("NAS: e.g. -- Notes", None, ("nas-eg-notes",), "nas-eg-notes-2"),
        ("界" * 150, None, (), "界" * 33),
        ("word-" * 100, None, (), "-".join(["word"] * 20)),
        ("Title", "custom-slug", (), "custom-slug"),
        ("Title", "custom-slug", ("custom-slug",), None),
    ],
)
def test_new_path_uses_a_bounded_slug_and_advances_collision_suffixes(
    root: Path, title: str, override: str | None, existing: tuple[str, ...], result: str | None
) -> None:
    for slug in existing:
        (root / f"sources/{DATE}-{slug}.md").touch()
    if result is None:
        with pytest.raises(KbError, match="path already exists"):
            record._new_path(root, DATE, title, override)
    else:
        assert record._new_path(root, DATE, title, override) == f"sources/{DATE}-{result}.md"


@pytest.mark.parametrize(
    ("override", "valid"),
    [("custom", True), ("café", True), ("", False), ("../escape", False), ("a" * 101, False)],
)
def test_slug_option(
    root: Path, monkeypatch: pytest.MonkeyPatch, override: str, valid: bool
) -> None:
    start_batch()
    stdin(monkeypatch, b"Body.")
    words = [*add_words(), "--slug", override]
    if valid:
        assert record.run(words) == 0
        assert (root / f"sources/{DATE}-{override}.md").exists()
    else:
        with pytest.raises(KbError, match="--slug must be"):
            record.run(words)


@pytest.mark.parametrize(
    ("body", "line"),
    [(b'password = "hunter2hunter2"', 1), (b'Intro.\r\n\r\npassword = "hunter2hunter2"', 3)],
)
def test_secret_refusal_uses_body_line_numbers(
    root: Path, monkeypatch: pytest.MonkeyPatch, body: bytes, line: int
) -> None:
    start_batch()
    stdin(monkeypatch, body)
    with pytest.raises(KbError, match=rf"possible secret .* in body line {line}\b"):
        record.run(add_words())
    assert sorted((root / "sources").iterdir()) == [root / OLD]


@pytest.mark.parametrize(
    ("previous_target", "next_target"),
    [
        pytest.param(OLD, None, id="direct-cycle"),
        pytest.param("sources/next.md", OLD, id="indirect-cycle"),
        pytest.param("sources/next.md", None, id="already-superseded"),
    ],
)
def test_supersede_refuses_a_new_record_that_already_points_forward(
    root: Path, previous_target: str, next_target: str | None
) -> None:
    start_batch()
    new_text = model.edit_front_matter(RECORD, "superseded_by", previous_target)
    (root / NEW).write_text(new_text, encoding="utf-8")
    next_text = (
        RECORD
        if next_target is None
        else model.edit_front_matter(RECORD, "superseded_by", next_target)
    )
    (root / "sources/next.md").write_text(next_text, encoding="utf-8")
    with pytest.raises(KbError, match="NEW already has superseded_by"):
        record.run(["supersede", OLD, NEW])
    assert (root / OLD).read_text(encoding="utf-8") == RECORD
    assert (root / NEW).read_text(encoding="utf-8") == new_text


@pytest.mark.parametrize(
    ("old_supersedes", "refuse"),
    [
        pytest.param("sources/h.md", True, id="mutual-supersede-cycle"),
        pytest.param("sources/other.md", False, id="longer-supersede-chain"),
    ],
)
def test_supersede_refuses_only_when_old_already_supersedes_new(
    root: Path, old_supersedes: str, refuse: bool
) -> None:
    start_batch()
    old_path = "sources/g.md"
    new_path = "sources/h.md"
    old_text = model.edit_front_matter(RECORD, "supersedes", old_supersedes)
    (root / old_path).write_text(old_text, encoding="utf-8")
    (root / new_path).write_text(RECORD, encoding="utf-8")
    if old_supersedes != new_path:
        (root / old_supersedes).write_text(RECORD, encoding="utf-8")

    if refuse:
        with pytest.raises(KbError, match="OLD already supersedes NEW"):
            record.run(["supersede", old_path, new_path])
        assert (root / old_path).read_text(encoding="utf-8") == old_text
        assert (root / new_path).read_text(encoding="utf-8") == RECORD
    else:
        assert record.run(["supersede", old_path, new_path]) == 0
        updated_old = model.parse_front_matter(old_path, (root / old_path).read_text())
        assert updated_old.scalar("superseded_by") == new_path


@pytest.mark.parametrize("fail_path", [OLD, NEW])
def test_supersede_writes_old_first_and_restores_it_if_new_fails(
    root: Path, monkeypatch: pytest.MonkeyPatch, fail_path: str
) -> None:
    start_batch()
    (root / NEW).write_text(RECORD, encoding="utf-8")
    real_write = articles.write
    writes: list[str] = []

    def write(root: Path, directory: Path, article: articles.Article, text: str, who: str) -> bool:
        writes.append(article.relpath)
        if article.relpath == fail_path:
            raise OSError("simulated write failure")
        return real_write(root, directory, article, text, who)

    monkeypatch.setattr(articles, "write", write)
    with pytest.raises(KbError, match="simulated write failure"):
        record.run(["supersede", OLD, NEW])
    assert writes == ([OLD] if fail_path == OLD else [OLD, NEW, OLD])
    assert (root / OLD).read_text(encoding="utf-8") == RECORD
    assert (root / NEW).read_text(encoding="utf-8") == RECORD


@pytest.mark.parametrize("committed", [False, True])
def test_supersede_does_not_read_unrelated_git_blobs(
    root: Path, monkeypatch: pytest.MonkeyPatch, committed: bool
) -> None:
    if committed:
        (root / NEW).write_text(RECORD, encoding="utf-8")
        git(root, "add", "--", NEW)
        git(root, "commit", "-qm", "Seed NEW")
    start_batch()
    if not committed:
        (root / NEW).write_text(RECORD, encoding="utf-8")
    blob_reads: list[tuple[str, ...]] = []
    real_run = git_module.run
    real_run_bytes = git_module.run_bytes

    def run(root_arg: Path, *words: str, **keywords: Any) -> subprocess.CompletedProcess[str]:
        if words and words[0] in {"cat-file", "show"}:
            blob_reads.append(words)
        return real_run(root_arg, *words, **keywords)

    def run_bytes(
        root_arg: Path, *words: str, **keywords: Any
    ) -> subprocess.CompletedProcess[bytes]:
        if words and words[0] in {"cat-file", "show"}:
            blob_reads.append(words)
        return real_run_bytes(root_arg, *words, **keywords)

    monkeypatch.setattr(git_module, "run", run)
    monkeypatch.setattr(git_module, "run_bytes", run_bytes)
    if committed:
        with pytest.raises(KbError, match="NEW must be added in the same batch"):
            record.run(["supersede", OLD, NEW])
    else:
        assert record.run(["supersede", OLD, NEW]) == 0
    assert blob_reads == []


@pytest.mark.parametrize("command", ["page", "record"])
def test_page_and_record_commands_keep_their_success_output(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    start_batch()
    capsys.readouterr()
    if command == "page":
        path = "knowledge/sub/page.md"
        assert page.run_new([path, "--template", "page", "--title", "Page"]) == 0
        expected = (
            f"Created: {path}\n"
            "Warning: unfinished page template placeholder. Replace the lead before publishing.\n"
        )
    else:
        stdin(monkeypatch, b"Body.")
        path = f"sources/{DATE}-research.md"
        assert record.run(add_words()) == 0
        expected = f"Added: {path}\n"

    assert capsys.readouterr().out == expected
    assert (root / path).is_file()


@pytest.mark.parametrize("command", ["page", "record"])
def test_page_and_record_commands_refuse_secret_findings_with_field_lines(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    start_batch()
    monkeypatch.setattr(
        secrets,
        "supplied_findings",
        lambda _directory, _command, _text: [("Fixture detector", 2)],
    )

    if command == "page":
        with pytest.raises(
            KbError,
            match=r"new: possible secret \(Fixture detector\) in page metadata line 2",
        ):
            page.run_new(["knowledge/sub/page.md", "--template", "page", "--title", "Page"])
        assert not (root / "knowledge/sub/page.md").exists()
    else:
        stdin(monkeypatch, b"Body.")
        with pytest.raises(
            KbError,
            match=(r"record: refused: possible secret \(Fixture detector\) in metadata line 2"),
        ):
            record.run(add_words())
        assert sorted((root / "sources").iterdir()) == [root / OLD]


@pytest.mark.parametrize("parent_symlink", [False, True])
def test_shared_path_refuses_a_file_or_parent_symlink(root: Path, parent_symlink: bool) -> None:
    path = "sources/nested/page.md"
    parent = root / "sources/nested"
    if parent_symlink:
        parent.symlink_to(root / "knowledge", target_is_directory=True)
    else:
        parent.mkdir()
        (root / path).symlink_to(root / "knowledge/a.md")
    with pytest.raises(KbError, match="symlink"):
        articles.create(root, root / ".git", path, "Body.", "record", directory="sources")
