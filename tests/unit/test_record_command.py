"""Record intake, naming, and supersession with isolated content repositories."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from kb import articles, lock, model, secrets, snapshot
from kb.args import Spec
from kb.commands import curate, page, record, writer
from kb.errors import KbError

from . import git_fakes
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
def test_supersede_checks_only_the_new_path_in_head(
    root: Path, monkeypatch: pytest.MonkeyPatch, committed: bool
) -> None:
    if committed:
        (root / NEW).write_text(RECORD, encoding="utf-8")
        git(root, "add", "--", NEW)
        git(root, "commit", "-qm", "Seed NEW")
    start_batch()
    if not committed:
        (root / NEW).write_text(RECORD, encoding="utf-8")
    calls = git_fakes.install(monkeypatch)

    def unexpected(*args: object) -> None:
        pytest.fail("loaded the entire HEAD snapshot")

    monkeypatch.setattr(snapshot, "read_head", unexpected)
    if committed:
        with pytest.raises(KbError, match="NEW must be added in the same batch"):
            record.run(["supersede", OLD, NEW])
    else:
        assert record.run(["supersede", OLD, NEW]) == 0
    tree_queries = [words for words in calls.calls if "ls-tree" in words]
    assert tree_queries == [
        ("--literal-pathspecs", "ls-tree", "-z", git(root, "rev-parse", "HEAD").strip(), "--", NEW)
    ]


@pytest.mark.parametrize(
    ("directory", "command", "path"),
    [
        ("knowledge", "new", "knowledge/sub/page.md"),
        ("sources", "record", f"sources/{DATE}-research.md"),
    ],
)
def test_page_and_record_use_the_shared_writer_and_content_path(
    root: Path, monkeypatch: pytest.MonkeyPatch, directory: str, command: str, path: str
) -> None:
    start_batch()
    stdin(monkeypatch, b"Body.")
    calls: list[tuple[str, str]] = []
    real_repository = writer.repository

    @contextmanager
    def repository(spec: Spec, who: str) -> Iterator[writer.Writer]:
        calls.append(("writer", who))
        with real_repository(spec, who) as target:
            yield target

    def scan(git_directory: Path, who: str, text: str) -> list[tuple[str, int]]:
        assert git_directory == root / ".git"
        assert text
        calls.append(("scan", who))
        return []

    monkeypatch.setattr(writer, "repository", repository)
    monkeypatch.setattr(secrets, "supplied_findings", scan)

    if directory == "knowledge":
        assert page.run_new([path, "--template", "page", "--title", "Page"]) == 0
    else:
        assert record.run(add_words()) == 0

    assert calls[0] == ("writer", command)
    assert all(call == ("scan", command) for call in calls[1:])
    assert len(calls) == (2 if directory == "knowledge" else 3)
    assert articles.page_path(root, path, command, directory).is_file()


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
