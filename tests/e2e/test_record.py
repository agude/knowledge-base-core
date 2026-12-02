"""Source records are written in batches and published by curate finish."""

import pytest

from kb import model

from .harness import Kb
from .test_hook import _commit, _install_hook


def _start(kb: Kb) -> str:
    result = kb("curate", "start", "--pages", "knowledge/infra/backups.md")
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[0].removeprefix("Created batch: ")


def _ok(kb: Kb, *words: str, stdin: str | None = None) -> str:
    result = kb(*words, stdin=stdin)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_add_reads_a_file_writes_synced_and_stays_in_the_batch(git_kb: Kb) -> None:
    batch = _start(git_kb)
    before = git_kb.git("rev-parse", "HEAD")
    body_file = git_kb.home / "research.md"
    body_file.write_bytes(b"Imported text.\r\n\r\n| A | B |\r\n| - | - |\r\n")

    output = _ok(
        git_kb,
        "record",
        "add",
        "--title",
        "Vendor guide",
        "--date",
        "2026-10-14",
        "--origin",
        "Vendor documentation",
        "--file",
        str(body_file),
    )

    relpath = "sources/2026-10-14-vendor-guide.md"
    assert output == f"Added: {relpath}\n"
    assert (git_kb.content / relpath).read_text(encoding="utf-8") == (
        "---\n"
        'title: "Vendor guide"\n'
        "date: 2026-10-14\n"
        'origin: "Vendor documentation"\n'
        "synced: 2026-10-26\n"
        "---\n"
        "\n"
        "Imported text.\n\n| A | B |\n| - | - |\n"
    )
    assert f"{relpath} | Vendor guide | source, synced 2026-10-26" in _ok(git_kb, "read", relpath)
    assert git_kb.git("rev-parse", "HEAD") == before
    assert git_kb.git("diff", "--cached", "--name-only") == ""
    assert f"{relpath}" in git_kb.git("status", "--porcelain")
    assert (git_kb.content / f"observations/batches/{batch}.json").is_file()


@pytest.mark.parametrize("stdin_option", [(), ("-",), ("--file", "-")])
def test_add_reads_stdin_and_numbers_a_collision(git_kb: Kb, stdin_option: tuple[str, ...]) -> None:
    _start(git_kb)
    output = _ok(
        git_kb,
        "record",
        "add",
        "--title",
        "Research note",
        "--date",
        "2026-10-20",
        "--origin",
        "Test source",
        *stdin_option,
        stdin="Body from stdin.",
    )
    relpath = "sources/2026-10-20-research-note.md"
    assert output == f"Added: {relpath}\n"
    assert (git_kb.content / relpath).read_text(encoding="utf-8").endswith("Body from stdin.\n")

    duplicate = git_kb(
        "record",
        "add",
        "--title",
        "Research note",
        "--date",
        "2026-10-20",
        "--origin",
        "Test source",
        stdin="Other body.",
    )
    assert duplicate.returncode == 0, duplicate.stderr
    assert duplicate.stdout == "Added: sources/2026-10-20-research-note-2.md\n"


def test_supersede_commits_old_record_metadata_and_new_record_backlink(git_kb: Kb) -> None:
    _install_hook(git_kb)
    old_path = git_kb.content / "sources/vendor-guide.md"
    old_before = old_path.read_text(encoding="utf-8")
    run = _start(git_kb)
    added = _ok(
        git_kb,
        "record",
        "add",
        "--title",
        "Vendor guide 2026",
        "--date",
        "2026-10-14",
        "--origin",
        "Vendor documentation",
        stdin="Updated instructions.\n",
    )
    new_path = added.removeprefix("Added: ").strip()

    assert _ok(git_kb, "record", "supersede", "vendor-guide.md", new_path) == (
        f"Superseded: sources/vendor-guide.md -> {new_path}\n"
    )
    assert git_kb.git("show", "HEAD:sources/vendor-guide.md") == old_before
    assert old_path.read_text(encoding="utf-8") == model.edit_front_matter(
        old_before, "superseded_by", new_path
    )
    assert "supersedes: sources/vendor-guide.md" in (git_kb.content / new_path).read_text(
        encoding="utf-8"
    )

    result = git_kb("curate", "finish", run, "--no-push")

    assert result.returncode == 0, result.stderr
    assert "Published locally; no origin configured" in result.stdout
    assert git_kb.git("show", "HEAD:sources/vendor-guide.md") == old_path.read_text(
        encoding="utf-8"
    )
    assert "- sources/vendor-guide.md (modified)" in git_kb.git("log", "-1", "--format=%B")
    assert git_kb.git("status", "--porcelain") == ""


def test_supersede_refuses_a_new_record_that_is_not_added_in_the_batch(git_kb: Kb) -> None:
    other = git_kb.content / "sources/other.md"
    other.write_text(
        "---\ntitle: Other\nsynced: 2026-10-01\n---\n\nOther record.\n",
        encoding="utf-8",
    )
    git_kb.git("add", "--", "sources/other.md")
    git_kb.git("commit", "-qm", "Add another source record")
    _start(git_kb)
    result = git_kb("record", "supersede", "sources/vendor-guide.md", "sources/other.md")

    assert result.returncode == 1
    assert "NEW must be added in the same batch" in result.stderr


def test_record_requires_open_batch_and_valid_date(git_kb: Kb) -> None:
    no_batch = git_kb(
        "record",
        "add",
        "--title",
        "Research",
        "--date",
        "2026-02-28",
        "--origin",
        "Source",
        stdin="Body.",
    )
    assert no_batch.returncode == 1
    assert "start a batch with kb curate start --pages PATH..." in no_batch.stderr

    result = git_kb(
        "record",
        "add",
        "--title",
        "Research",
        "--date",
        "2026-02-30",
        "--origin",
        "Source",
        stdin="Body.",
    )
    assert result.returncode == 1
    assert "valid YYYY-MM-DD date" in result.stderr

    _start(git_kb)
    invalid = git_kb(
        "record",
        "add",
        "--title",
        "Research",
        "--date",
        "2026-02-30",
        "--origin",
        "Source",
        stdin="Body.",
    )
    assert invalid.returncode == 1
    assert "valid YYYY-MM-DD date" in invalid.stderr
    assert not list((git_kb.content / "sources").glob("2026-02-30-*.md"))


def test_record_paths_never_escape_sources(git_kb: Kb) -> None:
    _start(git_kb)
    result = git_kb("record", "supersede", "../knowledge/infra/backups.md", "new.md")

    assert result.returncode == 1
    assert "expected a record path under sources/" in result.stderr


def test_record_scans_supplied_text_before_writing(git_kb: Kb) -> None:
    _start(git_kb)
    secret = 'password = "hunter2hunter2"'

    result = git_kb(
        "record",
        "add",
        "--title",
        "Research",
        "--date",
        "2026-10-27",
        "--origin",
        "Test source",
        stdin=secret,
    )

    assert result.returncode == 1
    assert "possible secret" in result.stderr
    assert not (git_kb.content / "sources/2026-10-27-research.md").exists()


@pytest.mark.parametrize("publish_with", ["hook", "finish"])
@pytest.mark.parametrize("renamed", [False, True])
def test_publication_rejects_nonregular_added_and_renamed_sources(
    git_kb: Kb, publish_with: str, renamed: bool
) -> None:
    sources = git_kb.content / "sources"
    destination = sources / "alias.md"
    if renamed:
        original = sources / ".gitkeep"
        original.symlink_to("../knowledge/infra/backups.md")
        git_kb.git("add", "--", "sources/.gitkeep")
        git_kb.git("commit", "-qm", "Seed a legacy symlink")
    if publish_with == "finish":
        _start(git_kb)
    if renamed:
        original.rename(destination)
    else:
        destination.symlink_to("../knowledge/infra/backups.md")
    head = git_kb.git("rev-parse", "HEAD")

    if publish_with == "finish":
        result = git_kb("curate", "finish", "--no-push")
        assert git_kb.git("diff", "--cached", "--name-only") == ""
    else:
        _install_hook(git_kb)
        git_kb.git("add", "--all", "--", "sources")
        result = _commit(git_kb, "Add a nonregular source")

    assert result.returncode == 1
    assert "new source entries must be regular files" in result.stderr
    assert git_kb.git("rev-parse", "HEAD") == head
    assert destination.is_symlink()


@pytest.mark.parametrize("fragment", ["", "#top", "#1"])
def test_read_reports_record_date_origin_and_replacement(git_kb: Kb, fragment: str) -> None:
    path = "sources/marked.md"
    (git_kb.content / path).write_text(
        "---\ntitle: Marked\ndate: 2026-10-23\norigin: Vendor notes\nsynced: 2026-10-26\n"
        "superseded_by: sources/replacement.md\n---\n\nTop.\n\n## Details\n\nBody.\n",
        encoding="utf-8",
    )

    output = _ok(git_kb, "read", path + fragment)

    assert output.splitlines()[0].endswith(
        " | source, synced 2026-10-26 | date 2026-10-23 | origin Vendor notes"
        " | superseded by sources/replacement.md"
    )


@pytest.mark.parametrize("publish_with", ["hook", "finish"])
def test_a_regular_gitkeep_can_be_removed_from_sources(git_kb: Kb, publish_with: str) -> None:
    path = "sources/.gitkeep"
    (git_kb.content / path).write_bytes(b"")
    git_kb.git("add", "--", path)
    git_kb.git("commit", "-qm", "Seed a source directory placeholder")
    if publish_with == "finish":
        _start(git_kb)
        (git_kb.content / path).unlink()
        result = git_kb("curate", "finish", "--no-push")
    else:
        _install_hook(git_kb)
        git_kb.git("rm", "--", path)
        result = _commit(git_kb, "Remove the source directory placeholder")

    assert result.returncode == 0, result.stderr
    assert git_kb.git("diff", "--name-only", "HEAD~1", "HEAD", "--", path) == f"{path}\n"
