"""In-process tests for kb gap's validation and protected write path."""

import io
import os
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from kb import cli, dates, lock, model, observation, question, secrets, write
from kb.commands import gap, sync

from . import git_fakes

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "content"
USAGE = (
    "Usage: kb gap --title TITLE --body TEXT --context PATH "
    "[--kind gap|conflict] [--target ARTICLE[#SLUG] --claim TEXT=SOURCE ...]\n"
)
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_COMMITTER_NAME": "Test Committer",
    "GIT_COMMITTER_EMAIL": "committer@example.invalid",
}


class FakeFcntl:
    """A no-contention POSIX lock backend for lock-release checks."""

    LOCK_EX = 2
    LOCK_NB = 4
    LOCK_UN = 8

    def flock(self, fd: int, operation: int, /) -> None:
        pass


def git(root: Path, *words: str) -> str:
    """Run Git with the isolated test identity."""
    result = subprocess.run(
        ["git", *words],
        cwd=root,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(root), **GIT_ENV},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout


def open_questions(root: Path) -> list[Path]:
    """The Markdown questions under questions/open."""
    directory = root / "questions" / "open"
    return sorted(directory.glob("*.md")) if directory.exists() else []


def run_gap(capsys: pytest.CaptureFixture[str], *words: str) -> tuple[int, str, str]:
    """Run the command in process and return status, stdout, and stderr."""
    status = cli.main(["gap", *words])
    captured = capsys.readouterr()
    return status, captured.out, captured.err


@pytest.fixture(autouse=True)
def isolated_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use a private home, config root, and working directory for each command test."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / "xdg-cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "xdg-data"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "localappdata"))
    monkeypatch.setenv("APPDATA", str(home / "appdata"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(home / ".goose"))
    monkeypatch.delenv("KB_CONTENT", raising=False)
    monkeypatch.delenv("KB_NOW", raising=False)
    monkeypatch.chdir(home)


@pytest.fixture
def content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Git content fixture and environment that names it."""
    for name, value in GIT_ENV.items():
        monkeypatch.setenv(name, value)
    root = tmp_path / "content"
    shutil.copytree(FIXTURE, root)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "--all")
    git(root, "commit", "-q", "-m", "Import the content fixture")
    monkeypatch.setenv("KB_CONTENT", str(root))
    monkeypatch.setenv("KB_LOCK_WAIT", "0")
    monkeypatch.setenv("KB_TODAY", "2026-10-26")
    return root


def test_help_and_top_level_registration(capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = run_gap(capsys, "--help")
    assert (status, err) == (0, "")
    assert out.startswith(USAGE)
    assert cli.main(["--help"]) == 0
    assert any(line.split()[:1] == ["gap"] for line in capsys.readouterr().out.splitlines())


@pytest.mark.parametrize(
    "words",
    [
        pytest.param(["--body", "Body", "--context", "infra"], id="missing-title"),
        pytest.param(["--title", "Title", "--context", "infra"], id="missing-body"),
        pytest.param(["--title", "Title", "--body", "Body"], id="missing-context"),
        pytest.param(
            ["stray", "--title", "Title", "--body", "Body", "--context", "infra"], id="stray-word"
        ),
        pytest.param(["--title", " ", "--body", "Body", "--context", "infra"], id="blank-title"),
        pytest.param(
            ["--title", "Title\nAgain", "--body", "Body", "--context", "infra"],
            id="multiline-title",
        ),
        pytest.param(
            ["--title", "Title", "--body", " \n\t ", "--context", "infra"], id="blank-body"
        ),
    ],
)
def test_usage_errors_do_not_write_questions(
    content: Path,
    capsys: pytest.CaptureFixture[str],
    words: list[str],
) -> None:
    before = open_questions(content)
    status, out, err = run_gap(capsys, *words)
    assert (status, out, err) == (1, "", USAGE)
    assert open_questions(content) == before
    assert git(content, "rev-list", "--count", "HEAD").strip() == "1"


def test_invalid_context_is_reported_and_changes_nothing(
    content: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = open_questions(content)
    for context, message in (
        (" ", "context must not be blank"),
        ("../outside", "context must not contain .. components"),
        ("/absolute", "context must be a relative path"),
        ("article.md#2", "context must not contain a fragment"),
        ("bad\x7fpath", "context must not contain control characters"),
    ):
        status, out, err = run_gap(
            capsys, "--title", "Title", "--body", "Body", "--context", context
        )
        assert (status, out) == (1, "")
        assert err == f"gap: {message}\n"
        assert open_questions(content) == before
    assert git(content, "status", "--porcelain") == ""
    monkeypatch.setenv("KB_LOCK_WAIT", "soon")
    status, out, err = run_gap(capsys, "--title", "Title", "--body", "Body", "--context", "infra")
    assert (status, out, err) == (1, "", USAGE)


def test_missing_context_path_is_refused_without_writing(
    content: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = open_questions(content)

    status, out, err = run_gap(
        capsys, "--title", "Title", "--body", "Body", "--context", "future/area"
    )

    assert (status, out) == (1, "")
    assert err == (
        "gap: V6: question context does not resolve: knowledge/future/area; use knowledge\n"
    )
    assert open_questions(content) == before
    assert git(content, "status", "--porcelain") == ""


def test_gap_rejects_an_existing_context_outside_the_curated_areas(
    content: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, out, err = run_gap(
        capsys,
        "--title",
        "Outside area",
        "--body",
        "Do not store this context.",
        "--context",
        "observations/pending",
    )

    assert (status, out, err) == (
        1,
        "",
        "gap: context must be under knowledge/ or sources/\n",
    )


@pytest.mark.parametrize(
    (
        "context_value",
        "extra_files",
        "expected_context",
        "gap_error",
        "questions_error",
        "existing_question",
    ),
    [
        pytest.param(
            "nas.md", (), "knowledge/infra/nas.md", None, None, None, id="unique-basename"
        ),
        pytest.param(
            "shared.md",
            ("knowledge/rules/shared.md", "sources/shared.md"),
            None,
            "matches 2 files",
            "matches 2 files",
            None,
            id="ambiguous-across-areas",
        ),
        pytest.param(
            "20261024T094659-8d6fecbe.md",
            (),
            "knowledge/20261024T094659-8d6fecbe.md",
            "question context does not resolve",
            None,
            "knowledge/20261024T094659-8d6fecbe.md",
            id="basename-outside-curated-areas",
        ),
        pytest.param(
            "README.md",
            ("README.md",),
            None,
            "context must be under",
            "context must be under",
            None,
            id="top-level-file",
        ),
        pytest.param("infra", (), "knowledge/infra", None, None, None, id="directory"),
        pytest.param(
            "knowledge/infra/nas.md",
            (),
            "knowledge/infra/nas.md",
            None,
            None,
            None,
            id="knowledge-prefix",
        ),
        pytest.param(
            "infra/nas.md", (), "knowledge/infra/nas.md", None, None, None, id="omitted-prefix"
        ),
    ],
)
def test_gap_and_questions_share_context_resolution(
    content: Path,
    capsys: pytest.CaptureFixture[str],
    context_value: str,
    extra_files: tuple[str, ...],
    expected_context: str | None,
    gap_error: str | None,
    questions_error: str | None,
    existing_question: str | None,
) -> None:
    for relative in extra_files:
        path = content / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Context fixture\n\nContext resolver test.\n", encoding="utf-8")
    if extra_files:
        git(content, "add", *extra_files)
    if existing_question is not None:
        (content / "questions/open/context-basename.md").write_text(
            f"---\ntitle: Existing context\ncontext: {existing_question}\n---\n\nQuestion body.\n",
            encoding="utf-8",
        )

    gap_status, gap_out, gap_err = run_gap(
        capsys,
        "--title",
        "Context resolver table",
        "--body",
        "Check this context.",
        "--context",
        context_value,
    )
    if gap_error is not None:
        assert gap_status == 1
        assert gap_out == ""
        assert gap_error in gap_err
    else:
        assert (gap_status, gap_err) == (0, "")
        assert gap_out.startswith("Wrote: questions/open/")

    questions_status = cli.main(["questions", "--context", context_value])
    questions_output = capsys.readouterr()
    if questions_error is not None:
        assert questions_status == 1
        assert questions_error in questions_output.err
    else:
        assert questions_status == 0
        if expected_context is None:
            assert questions_output.out == "No questions match.\n"
        else:
            expected_title = (
                "Existing context" if existing_question is not None else "Context resolver table"
            )
            assert f" | {expected_context} | {expected_title}" in questions_output.out


@pytest.mark.parametrize(
    ("options", "message"),
    [
        pytest.param(["--kind", "proposal"], "--kind must be gap or conflict", id="bad-kind"),
        pytest.param(
            ["--kind", "conflict", "--target", "knowledge/infra/backups.md#schedule"],
            "conflicts need --target and at least two --claim values",
            id="missing-claims",
        ),
        pytest.param(
            [
                "--kind",
                "conflict",
                "--target",
                "knowledge/infra/backups.md#schedule",
                "--claim",
                "One=sources/vendor-guide.md#1",
            ],
            "conflicts need --target and at least two --claim values",
            id="one-claim",
        ),
        pytest.param(
            ["--target", "knowledge/infra/backups.md#schedule"],
            "--target and --claim require --kind conflict",
            id="target-on-gap",
        ),
    ],
)
def test_conflict_options_are_checked_before_writing(
    content: Path,
    capsys: pytest.CaptureFixture[str],
    options: list[str],
    message: str,
) -> None:
    before = open_questions(content)

    status, out, err = run_gap(
        capsys,
        "--title",
        "Title",
        "--body",
        "Body",
        "--context",
        "infra",
        *options,
    )

    assert (status, out, err) == (1, "", f"gap: {message}\n")
    assert open_questions(content) == before
    assert git(content, "status", "--porcelain") == ""


def test_conflict_claims_split_at_the_last_equals_and_targets_require_slugs(
    content: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, out, err = run_gap(
        capsys,
        "--title",
        "NAS owner conflict",
        "--body",
        "The records disagree.",
        "--context",
        "infra",
        "--kind",
        "conflict",
        "--target",
        "knowledge/infra/nas.md#restart-order",
        "--claim",
        "The version is A=B=sources/vendor-guide.md#1",
        "--claim",
        "The version is C=Alex, 2026-11-01",
    )

    assert (status, err) == (0, "")
    path = out.removeprefix("Wrote: ").strip()
    document = model.parse_front_matter(path, (content / path).read_text(encoding="utf-8"))
    assert document.scalar("target") == "knowledge/infra/nas.md#restart-order"
    assert question.read_claims(document) == (
        question.Claim("The version is A=B", "sources/vendor-guide.md#1"),
        question.Claim("The version is C", "Alex, 2026-11-01"),
    )


@pytest.mark.parametrize("fragment", ["1", "Restart order"])
def test_conflict_targets_do_not_store_numbered_or_raw_heading_fragments(
    content: Path, capsys: pytest.CaptureFixture[str], fragment: str
) -> None:
    before = open_questions(content)
    status, out, err = run_gap(
        capsys,
        "--title",
        "Invalid target",
        "--body",
        "The records disagree.",
        "--context",
        "infra",
        "--kind",
        "conflict",
        "--target",
        f"knowledge/infra/nas.md#{fragment}",
        "--claim",
        "First=sources/vendor-guide.md",
        "--claim",
        "Second=Alex, 2026-11-01",
    )

    assert status == 1
    assert out == ""
    assert "conflict target has no heading slug" in err
    assert open_questions(content) == before


@pytest.mark.parametrize(
    ("target", "first_claim", "expected_target", "expected_source"),
    [
        pytest.param(
            "infra/nas.md",
            "First=sources/vendor-guide.md#1",
            "knowledge/infra/nas.md",
            "sources/vendor-guide.md#1",
            id="page-title-target",
        ),
        pytest.param(
            "infra/nas.md#restart-order",
            "First=sources/vendor-guide.md#1",
            "knowledge/infra/nas.md#restart-order",
            "sources/vendor-guide.md#1",
            id="knowledge-relative-target",
        ),
        pytest.param(
            "nas.md#restart-order",
            "First=sources/vendor-guide.md#1",
            "knowledge/infra/nas.md#restart-order",
            "sources/vendor-guide.md#1",
            id="unique-target-basename",
        ),
        pytest.param(
            "knowledge/infra/nas.md#restart-order",
            "First=vendor-guide.md",
            "knowledge/infra/nas.md#restart-order",
            "sources/vendor-guide.md",
            id="unique-claim-basename",
        ),
        pytest.param(
            "knowledge/infra/nas.md#restart-order",
            "First=./sources/vendor-guide.md",
            "knowledge/infra/nas.md#restart-order",
            "sources/vendor-guide.md",
            id="dot-source-path",
        ),
        pytest.param(
            "knowledge/rules/../infra/nas.md#restart-order",
            "First=sources/vendor-guide.md#1",
            "knowledge/infra/nas.md#restart-order",
            "sources/vendor-guide.md#1",
            id="target-parent-within-knowledge",
        ),
        pytest.param(
            "knowledge/infra/nas.md#restart-order",
            "First=sources/x/../vendor-guide.md#1",
            "knowledge/infra/nas.md#restart-order",
            "sources/vendor-guide.md#1",
            id="claim-parent-within-sources",
        ),
        pytest.param(
            "knowledge/infra/nas.md#restart-order",
            "First=20261024T094659-8d6fecbe.md",
            "knowledge/infra/nas.md#restart-order",
            "observations/archived/20261024T094659-8d6fecbe.md",
            id="pending-observation-basename",
        ),
    ],
)
def test_conflict_paths_store_canonical_index_paths(
    content: Path,
    capsys: pytest.CaptureFixture[str],
    target: str,
    first_claim: str,
    expected_target: str,
    expected_source: str,
) -> None:
    status, out, err = run_gap(
        capsys,
        "--title",
        "Canonical paths",
        "--body",
        "The sources disagree.",
        "--context",
        "infra",
        "--kind",
        "conflict",
        "--target",
        target,
        "--claim",
        first_claim,
        "--claim",
        "Second=Alex, 2026-11-01",
    )

    assert (status, err) == (0, "")
    path = out.removeprefix("Wrote: ").strip()
    document = model.parse_front_matter(path, (content / path).read_text(encoding="utf-8"))
    assert document.scalar("target") == expected_target
    assert question.read_claims(document)[0].source == expected_source


def test_ambiguous_claim_basename_lists_the_indexed_candidates(
    content: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for directory in ("left", "right"):
        path = content / "sources" / directory / "shared.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Shared source\n\nEvidence.\n", encoding="utf-8")
    git(content, "add", "sources/left/shared.md", "sources/right/shared.md")

    status, out, err = run_gap(
        capsys,
        "--title",
        "Ambiguous claim source",
        "--body",
        "The sources disagree.",
        "--context",
        "infra",
        "--kind",
        "conflict",
        "--target",
        "knowledge/infra/nas.md#restart-order",
        "--claim",
        "First=shared.md",
        "--claim",
        "Second=Alex, 2026-11-01",
    )

    assert status == 1
    assert out == ""
    assert 'gap: "shared.md" matches 2 files:' in err
    assert "  sources/left/shared.md" in err
    assert "  sources/right/shared.md" in err


@pytest.mark.parametrize(
    ("target", "first_claim", "expected_field", "expected_message"),
    [
        pytest.param(
            "#restart-order",
            "First=sources/vendor-guide.md",
            "target",
            "must not be blank",
            id="blank-target",
        ),
        pytest.param(
            "knowledge/infra/nas.md#restart-order",
            "First=#section",
            "claim source",
            "must not be blank",
            id="blank-claim-source",
        ),
        pytest.param(
            "knowledge/../sources/vendor-guide.md#1",
            "First=sources/vendor-guide.md",
            "target",
            "must stay within its area",
            id="target-traversal-outside-area",
        ),
        pytest.param(
            "knowledge/infra/nas.md#restart-order",
            "First=sources/../knowledge/nas.md",
            "claim source",
            "must stay within its area",
            id="claim-traversal-outside-area",
        ),
    ],
)
def test_file_locator_errors_name_their_field(
    content: Path,
    capsys: pytest.CaptureFixture[str],
    target: str,
    first_claim: str,
    expected_field: str,
    expected_message: str,
) -> None:
    status, out, err = run_gap(
        capsys,
        "--title",
        "Bad file locator",
        "--body",
        "Do not write this conflict.",
        "--context",
        "infra",
        "--kind",
        "conflict",
        "--target",
        target,
        "--claim",
        first_claim,
        "--claim",
        "Second=Alex, 2026-11-01",
    )

    assert (status, out) == (1, "")
    assert f"gap: {expected_field} {expected_message}\n" == err


def test_ambiguous_target_basename_lists_the_indexed_candidates(
    content: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for area in ("left", "right"):
        target = content / "knowledge" / area / "same.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# Same\n\n## Detail\n\nText.\n", encoding="utf-8")
    git(content, "add", "knowledge/left/same.md", "knowledge/right/same.md")

    status, out, err = run_gap(
        capsys,
        "--title",
        "Ambiguous target",
        "--body",
        "The sources disagree.",
        "--context",
        "infra",
        "--kind",
        "conflict",
        "--target",
        "same.md#detail",
        "--claim",
        "First=sources/vendor-guide.md",
        "--claim",
        "Second=Alex, 2026-11-01",
    )

    assert status == 1
    assert out == ""
    assert 'gap: "same.md" matches 2 files:' in err
    assert "  knowledge/left/same.md" in err
    assert "  knowledge/right/same.md" in err


def test_gap_validates_conflict_targets_against_the_index_snapshot(
    content: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    article = content / "knowledge/infra/nas.md"
    committed = article.read_text(encoding="utf-8")
    staged = committed.replace("## Restart order", "## Staged heading\n\n### Staged child")
    article.write_text(staged, encoding="utf-8")
    git(content, "add", "knowledge/infra/nas.md")
    article.write_text(
        committed.replace("## Restart order", "## Worktree heading"), encoding="utf-8"
    )

    status, out, err = run_gap(
        capsys,
        "--title",
        "Staged heading conflict",
        "--body",
        "Use the staged heading.",
        "--context",
        "infra",
        "--kind",
        "conflict",
        "--target",
        "knowledge/infra/nas.md#staged-child",
        "--claim",
        "First=sources/vendor-guide.md",
        "--claim",
        "Second=Alex, 2026-11-01",
    )

    assert (status, err) == (0, "")
    path = out.removeprefix("Wrote: ").strip()
    assert 'target: "knowledge/infra/nas.md#staged-child"' in (content / path).read_text(
        encoding="utf-8"
    )
    assert git(content, "diff", "--cached", "--name-only").strip() == "knowledge/infra/nas.md"


def test_identical_claims_are_refused_before_writing(
    content: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, out, err = run_gap(
        capsys,
        "--title",
        "Duplicate claims",
        "--body",
        "Repeated.",
        "--context",
        "infra",
        "--kind",
        "conflict",
        "--target",
        "knowledge/infra/nas.md#restart-order",
        "--claim",
        "Same=sources/vendor-guide.md",
        "--claim",
        "Same=sources/vendor-guide.md",
    )

    assert (status, out, err) == (
        1,
        "",
        "gap: claims must not repeat the same text and source\n",
    )


def test_gap_scans_supplied_text_once_and_cleans_private_git_scratch(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    original = secrets.findings
    directories: list[Path] = []
    texts: list[str] = []

    def track(directory: Path, text: str) -> list[tuple[str, int]]:
        directories.append(directory)
        texts.append(text)
        return original(directory, text)

    monkeypatch.setattr(secrets, "findings", track)

    status, _, err = run_gap(
        capsys, "--title", "One scan", "--body", "Ordinary text.", "--context", "infra"
    )

    assert (status, err) == (0, "")
    assert directories == [content / ".git" / "kb-tmp"]
    assert texts == ["title: One scan\ncontext: infra\n\nOrdinary text.\n"]
    assert list(directories[0].iterdir()) == []


def test_non_git_content_root_is_reported_with_the_gap_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "plain"
    shutil.copytree(FIXTURE, root)
    monkeypatch.setenv("KB_CONTENT", str(root))
    status, out, err = run_gap(capsys, "--title", "Title", "--body", "Body", "--context", "infra")
    assert (status, out) == (1, "")
    assert err == f"gap: the content repository is not a git repository: {root.resolve()}\n"


def test_missing_content_configuration_is_reported_with_the_gap_prefix(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("KB_CONTENT", raising=False)
    status, out, err = run_gap(capsys, "--title", "Title", "--body", "Body", "--context", "infra")
    assert (status, out) == (1, "")
    assert err.startswith("gap: knowledge base: no content repository")


def test_os_error_from_the_scratch_directory_uses_the_gap_prefix(
    content: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scratch = content / ".git" / "kb-tmp"
    scratch.write_text("not a directory", encoding="utf-8")
    status, out, err = run_gap(capsys, "--title", "Title", "--body", "Body", "--context", "infra")
    assert (status, out) == (1, "")
    assert re.match(r"gap: \[(Errno|WinError) \d+\]", err)
    assert scratch.read_text(encoding="utf-8") == "not a directory"


def test_invalid_utf8_stdin_is_refused_before_content_changes(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = open_questions(content)
    monkeypatch.setattr(
        sys,
        "stdin",
        io.TextIOWrapper(io.BytesIO(b"\xff\xfe"), encoding="utf-8"),
    )
    status, out, err = run_gap(capsys, "--title", "Title", "--body", "-", "--context", "infra")
    assert (status, out) == (1, "")
    assert err.startswith("gap: standard input is not UTF-8")
    assert open_questions(content) == before


def test_valid_utf8_stdin_is_kept_as_read(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "stdin",
        io.TextIOWrapper(io.BytesIO("First café line.\nSecond line.".encode()), encoding="utf-8"),
    )
    status, out, err = run_gap(capsys, "--title", "Stdin", "--body", "-", "--context", "infra")
    assert status == 0
    assert err == ""
    relative = out.removeprefix("Wrote: ").removesuffix("\n")
    text = (content / relative).read_text(encoding="utf-8")
    assert text.endswith("First café line.\nSecond line.\n")


def test_success_writes_exact_bytes_commits_one_path_and_reads_back(
    content: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KB_NOW", "2026-10-26T12:00:05Z")
    monkeypatch.setattr(socket, "gethostname", lambda: "test-host.local")
    title = 'Say "hi" \\ café'
    body = "The owner is not listed."
    status, out, err = run_gap(
        capsys, "--title", title, "--body", body, "--context", "./infra/./nas.md/"
    )
    assert (status, err) == (0, "")
    assert out.startswith("Wrote: questions/open/20261026T120005-")
    relative = out.removeprefix("Wrote: ").removesuffix("\n")
    assert relative.startswith("questions/open/")
    question = content / relative
    home = (tmp_path / "home").resolve()
    assert question.read_text(encoding="utf-8") == (
        "---\n"
        'title: "Say \\"hi\\" \\\\ café"\n'
        'context: "knowledge/infra/nas.md"\n'
        "source: session\n"
        f'project: "{observation.escape(str(home))}"\n'
        'host: "test-host"\n'
        "created: 2026-10-26T12:00:05Z\n"
        "---\n"
        "\n"
        f"{body}\n"
    )
    assert git(content, "log", "-1", "--format=%s") == f"Ask: {title}\n"
    assert git(content, "show", "--name-only", "--format=", "HEAD").split() == [relative]
    assert git(content, "status", "--porcelain") == ""
    assert list((content / ".git" / "kb-tmp").iterdir()) == []

    read_status = cli.main(["read", relative])
    read_output = capsys.readouterr().out
    assert read_status == 0
    assert body in read_output


def test_sync_recovery_at_lock_acquisition_does_not_remove_gap_scratch(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    original_lock = lock.write_lock

    @contextmanager
    def recover_then_lock(git_directory: Path, wait: int, backend: lock.Backend) -> Iterator[None]:
        sync.recover(content, git_directory, observation.short_host(socket.gethostname()))
        with original_lock(git_directory, wait, backend):
            yield

    monkeypatch.setattr(lock, "write_lock", recover_then_lock)

    status, out, err = run_gap(
        capsys,
        "--title",
        "Recovery boundary",
        "--body",
        "Keep scratch.",
        "--context",
        "infra",
    )

    assert (status, err) == (0, "")
    assert out.startswith("Wrote: questions/open/")
    assert list((content / ".git" / "kb-tmp").iterdir()) == []


def test_secrets_in_each_supplied_field_are_refused_without_publication(
    content: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = open_questions(content)
    cases = (
        ('password = "hunter2hunter2"', "safe body", "infra", "at title"),
        ("Safe title", "safe body", 'password = "hunter2hunter2"', "at context"),
        ("Safe title", 'password = "hunter2hunter2"', "infra", "at body line 1"),
    )
    for title, body, context, location in cases:
        status, out, err = run_gap(
            capsys,
            "--title",
            title,
            "--body",
            body,
            "--context",
            context,
        )
        assert (status, out) == (1, "")
        assert "gap: refused: possible secret (Secret Keyword) " + location in err
        assert "remove or redact it, then run kb gap again" in err
        assert "hunter2" not in err
        assert open_questions(content) == before
    assert git(content, "status", "--porcelain") == ""


def test_question_filename_collision_uses_a_new_random_suffix(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KB_NOW", "2026-10-26T12:00:05Z")
    first = content / "questions" / "open" / "20261026T120005-00000001.md"
    first.write_text("Existing collision.\n", encoding="utf-8")
    draws = iter(
        [b"\xaa\xaa\xaa\xaa", b"\xbb\xbb\xbb\xbb", b"\x00\x00\x00\x01", b"\x00\x00\x00\x02"]
    )
    monkeypatch.setattr(os, "urandom", lambda size: next(draws))
    status, out, err = run_gap(
        capsys, "--title", "Collision", "--body", "Use the next suffix.", "--context", "infra"
    )
    assert (status, err) == (0, "")
    assert out == "Wrote: questions/open/20261026T120005-00000002.md\n"
    assert first.read_text(encoding="utf-8") == "Existing collision.\n"
    assert (content / "questions" / "open" / "20261026T120005-00000002.md").is_file()
    assert git(content, "show", "--name-only", "--format=", "HEAD").split() == [
        "questions/open/20261026T120005-00000002.md"
    ]


def test_a_record_name_collision_preserves_the_existing_scratch_file(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scratch = content / ".git" / "kb-tmp"
    scratch.mkdir()
    collision = scratch / "record-01020304.md"
    collision.write_text("Keep this file.\n", encoding="utf-8")
    draws = iter(
        [
            b"\xaa\xaa\xaa\xaa",
            b"\x01\x02\x03\x04",
            b"\x05\x06\x07\x08",
            b"\x00\x00\x00\x01",
        ]
    )
    monkeypatch.setattr(os, "urandom", lambda size: next(draws))

    status, out, err = run_gap(
        capsys,
        "--title",
        "Scratch collision",
        "--body",
        "Keep it.",
        "--context",
        "infra",
    )

    assert (status, err) == (0, "")
    assert out.startswith("Wrote: questions/open/")
    assert collision.read_text(encoding="utf-8") == "Keep this file.\n"
    assert sorted(path.name for path in scratch.iterdir()) == [collision.name]


def test_failed_staging_removes_the_new_question_and_preserves_existing_questions(
    content: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = open_questions(content)
    index_lock = content / ".git" / "index.lock"
    index_lock.write_text("held", encoding="utf-8")
    status, out, err = run_gap(
        capsys, "--title", "Stage failure", "--body", "Do not publish.", "--context", "infra"
    )
    assert (status, out) == (1, "")
    assert err.startswith("gap: commit failed:")
    assert open_questions(content) == before
    assert list((content / ".git" / "kb-tmp").iterdir()) == []
    assert index_lock.read_text(encoding="utf-8") == "held"


@pytest.mark.parametrize("interrupted_command", ["add", "commit"])
def test_interruption_removes_only_the_new_question_and_releases_locks(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupted_command: str,
) -> None:
    existing = content / "questions" / "open" / "existing.md"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("---\ntitle: Existing\n---\n\nKeep me.\n", encoding="utf-8")
    git(content, "add", "questions/open/existing.md")
    before = open_questions(content)
    fake = git_fakes.install(monkeypatch)
    original_git = fake.real_run

    def interrupt_git(root: Path, *words: str) -> subprocess.CompletedProcess[str]:
        if words[0] == interrupted_command:
            if interrupted_command == "add":
                original_git(root, *words)
            raise KeyboardInterrupt
        return original_git(root, *words)

    fake.wrap(interrupt_git)
    with pytest.raises(KeyboardInterrupt):
        gap._record(
            content,
            "Interrupted",
            "infra",
            "Keep the old question.",
            0,
            when=dates.now({"KB_NOW": "2026-10-26T12:00:00Z"}),
        )

    assert open_questions(content) == before
    assert git(content, "status", "--porcelain") == "A  questions/open/existing.md\n"
    assert list((content / ".git" / "kb-tmp").iterdir()) == []
    backend = lock.FlockBackend(FakeFcntl())
    fd = lock.acquire_kernel(content / ".git" / lock.KERNEL_LOCK, backend, 0)
    backend.unlock(fd)
    os.close(fd)


@pytest.mark.parametrize("failed_command", ["ls-files", "rm"])
def test_rollback_failure_is_reported_and_keeps_the_question_for_recovery(
    content: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failed_command: str,
) -> None:
    before = set(open_questions(content))
    fake = git_fakes.install(monkeypatch)
    original_git = fake.real_run

    def fail_git(root: Path, *words: str) -> subprocess.CompletedProcess[str]:
        if words[0] in ("commit", failed_command):
            return subprocess.CompletedProcess(["git", *words], 1, "", "index unavailable\n")
        return original_git(root, *words)

    fake.wrap(fail_git)
    status, out, err = run_gap(
        capsys,
        "--title",
        "Retain on cleanup failure",
        "--body",
        "Recover me.",
        "--context",
        "infra",
    )
    assert (status, out) == (1, "")
    assert err.startswith("gap: rollback failed for questions/open/")
    assert "inspect Git status before retrying" in err
    assert "index unavailable" in err
    published = set(open_questions(content)) - before
    assert len(published) == 1
    question = published.pop()
    assert question.read_text(encoding="utf-8").endswith("Recover me.\n")
    assert git(content, "diff", "--cached", "--name-only").splitlines() == [
        question.relative_to(content).as_posix()
    ]
    assert list((content / ".git" / "kb-tmp").iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need privilege")
@pytest.mark.parametrize("relative", ["questions", "questions/open"])
@pytest.mark.parametrize("target_kind", ["internal", "external"])
def test_refuses_publication_through_a_symlinked_directory(
    content: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    relative: str,
    target_kind: str,
) -> None:
    external = content / "safe-area" if target_kind == "internal" else tmp_path / "external"
    external.mkdir()
    if relative == "questions":
        external_open = external / "open"
        external_open.mkdir()
    else:
        external_open = external
    existing = external_open / "existing.md"
    existing.write_text("keep", encoding="utf-8")
    link = content / relative
    link.rename(tmp_path / "original-directory")
    try:
        link.symlink_to(external, target_is_directory=True)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"symlink creation unavailable: {error}")
    names = sorted(path.relative_to(external) for path in external.rglob("*"))
    index = git(content, "ls-files", "--stage")
    scan_calls: list[Path] = []

    def track_scan(directory: Path, _text: str) -> list[tuple[str, int]]:
        scan_calls.append(directory)
        return []

    monkeypatch.setattr(write, "_commit", lambda *_args: None)
    monkeypatch.setattr(secrets, "findings", track_scan)

    status, out, err = run_gap(
        capsys,
        "--title",
        "Unsafe path",
        "--body",
        "Keep outside.",
        "--context",
        "infra",
    )

    assert (status, out) == (1, "")
    assert "content directory is a symlink" in err
    assert scan_calls == []
    assert sorted(path.relative_to(external) for path in external.rglob("*")) == names
    assert existing.read_text(encoding="utf-8") == "keep"
    assert git(content, "ls-files", "--stage") == index
