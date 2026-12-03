"""End-to-end tests for `kb export` against isolated fixture repositories."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from .harness import GIT_ISOLATION, Kb, run_git


def make_export_repository(root: Path) -> tuple[Path, Path, Path]:
    """Create a working repository, a bare history repo, and a plain content archive."""
    repository = root / "repository"
    knowledge = repository / "knowledge" / "area"
    sources = repository / "sources"
    questions = repository / "questions" / "open"
    observations = repository / "observations" / "archived"
    pending_observations = repository / "observations" / "pending"
    knowledge.mkdir(parents=True)
    sources.mkdir(parents=True)
    questions.mkdir(parents=True)
    observations.mkdir(parents=True)
    pending_observations.mkdir(parents=True)
    (pending_observations / "still-pending.md").write_text(
        "Pending observation.\n", encoding="utf-8"
    )
    (repository / "knowledge" / "index.md").write_text(
        "---\ntitle: Existing knowledge index\n---\n# Existing knowledge index\n",
        encoding="utf-8",
    )
    (knowledge / "index.md").write_text(
        "---\ntitle: Existing area index\n---\n# Existing area index\n",
        encoding="utf-8",
    )
    (knowledge / "old.md").write_text(
        "---\ntitle: Original name\nverified: old\nttl: 10\nunknown: kept\n---\n"
        "# Original name\n\n## Same\n\nOld page.\n",
        encoding="utf-8",
    )
    (knowledge / "gone.md").write_text(
        "---\ntitle: Gone title\n---\n# Gone title\n", encoding="utf-8"
    )
    (knowledge / "page.md").write_text(
        "---\ntitle: Current page\nsources: old\n---\n# Current page\n\n"
        "## Same\n\nCurrent best value.[^obs]\n\n"
        "Outside [question](../../questions/open/gap.md) and [record](../../sources/guide.md#1).\n\n"
        "[^obs]: `observations/archived/not-published.md#1`; "
        "`observations/archived/still-pending.md#s`; Alex, 2026-11-30\n\n"
        "<!-- kb-section: ttl=10 -->\n",
        encoding="utf-8",
    )
    (knowledge / "diagram.bin").write_bytes(b"\x00\xfffixture\r\n")
    (sources / "guide.md").write_text(
        "---\ntitle: Source guide\nconflict: legacy\n---\n# Source guide\n", encoding="utf-8"
    )
    (questions / "20261101-conflict.md").write_text(
        '---\ntitle: "Backup\'s Non-Root (weekly) *schedule*"\nkind: conflict\n'
        "target: knowledge/area/page.md#same\nclaims:\n"
        '  - {"text": "The schedule is weekly", "source": "sources/guide.md#1"}\n'
        '  - {"text": "The schedule is daily", "source": "Alex, 2026-11-30"}\n'
        "---\n\nThe two claims disagree.\n",
        encoding="utf-8",
    )
    (questions / "20261101-gap.md").write_text(
        "---\ntitle: Unanswered gap\nkind: gap\n---\n\nGap text.\n", encoding="utf-8"
    )

    run_git(repository, "init", "-q", "-b", "main")
    run_git(repository, "add", "--all")
    commit(repository, "Import fixture", "2026-11-01T12:00:00-08:00")

    (knowledge / "old.md").rename(knowledge / "renamed.md")
    renamed = knowledge / "renamed.md"
    renamed.write_text(
        renamed.read_text(encoding="utf-8").replace("Original name", "Renamed current title"),
        encoding="utf-8",
    )
    run_git(repository, "add", "--all")
    commit(repository, "Move the page", "2026-11-02T12:00:00-08:00")

    (knowledge / "gone.md").unlink()
    run_git(repository, "add", "--all")
    commit(repository, "Remove obsolete page", "2026-11-03T12:00:00-08:00")

    (observations / "observation-only.md").write_text("Observation only.\n", encoding="utf-8")
    run_git(repository, "add", "--all")
    commit(repository, "Record observation only", "2026-11-04T12:00:00-08:00")

    (knowledge / "page.md").write_text(
        (knowledge / "page.md").read_text(encoding="utf-8") + "\nMixed update.\n",
        encoding="utf-8",
    )
    (observations / "mixed.md").write_text("Mixed observation.\n", encoding="utf-8")
    run_git(repository, "add", "--all")
    commit(repository, "Update a page with an observation", "2026-11-05T12:00:00-08:00")

    run_git(repository, "checkout", "-q", "-b", "side")
    (knowledge / "merged.md").write_text(
        "---\ntitle: Merged page\n---\n# Merged page\n", encoding="utf-8"
    )
    run_git(repository, "add", "--all")
    commit(repository, "Add merged page", "2026-11-06T12:00:00-08:00")
    run_git(repository, "checkout", "-q", "main")
    (knowledge / "main-only.md").write_text(
        "---\ntitle: Main page\n---\n# Main page\n", encoding="utf-8"
    )
    run_git(repository, "add", "--all")
    commit(repository, "Add main page", "2026-11-07T12:00:00-08:00")
    merge_date = "2026-11-08T12:00:00-08:00"
    run_git_with_date(
        repository,
        "-c",
        "user.name=Test Author",
        "-c",
        "user.email=author@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "merge",
        "--no-ff",
        "-m",
        "Merge side content",
        "side",
        timestamp=merge_date,
    )

    bare = root / "content.git"
    run_git(root, "init", "--bare", "-q", "-b", "main", str(bare))
    run_git(repository, "push", "-q", str(bare), "main")

    archive = root / "archive"
    for area in ("knowledge", "sources"):
        shutil.copytree(repository / area, archive / area)
    shutil.copytree(repository / "questions" / "open", archive / "questions" / "open")
    return repository, bare, archive


def commit(repository: Path, subject: str, timestamp: str) -> None:
    """Commit staged fixture changes with a fixed author and committer date."""
    run_git_with_date(
        repository,
        "-c",
        "user.name=Test Author",
        "-c",
        "user.email=author@example.invalid",
        "commit",
        "-q",
        "-m",
        subject,
        timestamp=timestamp,
    )


def run_git_with_date(repository: Path, *arguments: str, timestamp: str) -> None:
    """Run a fixture Git command with a recorded date and isolated configuration."""
    subprocess.run(
        ["git", *arguments],
        cwd=repository,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(repository),
            **GIT_ISOLATION,
            "GIT_AUTHOR_DATE": timestamp,
            "GIT_COMMITTER_DATE": timestamp,
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=60,
    )


def test_export_builds_bare_repo_history_and_preserves_relative_tree(
    tmp_path: Path, kb: Kb
) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    output = tmp_path / "site"

    result = kb("export", str(output), "--git-dir", str(bare), "--root", str(archive))

    assert result.returncode == 0, result.stderr
    inventory = json.loads((output / ".kb-export").read_text(encoding="utf-8"))
    assert list(inventory) == sorted(inventory)
    assert inventory == {
        path.relative_to(output).as_posix(): (
            None if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
        )
        for path in output.rglob("*")
        if path != output / ".kb-export"
    }
    assert (output / "knowledge/area/page.md").is_file()
    assert (output / "sources/guide.md").is_file()
    assert (output / "index.md").is_file()
    assert (
        (output / "index.md")
        .read_text(encoding="utf-8")
        .startswith('---\ntitle: "Knowledge base"\n---\n')
    )
    assert (
        (output / "knowledge/index.md")
        .read_text(encoding="utf-8")
        .startswith("---\ntitle: Existing knowledge index")
    )
    assert (output / "knowledge/index.generated.md").is_file()
    assert (output / "knowledge/area/index.generated.md").is_file()
    assert "knowledge/index.generated.md" in (output / "index.md").read_text(encoding="utf-8")

    page = (output / "knowledge/area/page.md").read_text(encoding="utf-8")
    assert "sources: old" not in page
    assert "<!-- kb-section:" not in page
    assert "observations/archived/not-published.md#1" in page
    assert "observations/archived/still-pending.md#s" in page
    assert "[question](" not in page
    assert "[record](../../sources/guide.md#1)" in page
    assert (output / "knowledge/area/../../sources/guide.md").is_file()
    assert "Alex, 2026-11-30" in page
    assert (output / "knowledge/area/diagram.bin").read_bytes() == b"\x00\xfffixture\r\n"

    disputed = (output / "disputed.md").read_text(encoding="utf-8")
    assert "Backup's Non-Root (weekly)" in disputed
    assert "The schedule is weekly" in disputed
    assert "Unanswered gap" not in disputed
    assert "> [!warning] Disputed: Backup's Non-Root (weekly) \\*schedule\\*" in page
    assert r"> - The schedule is weekly — [sources/guide.md\#1](../../sources/guide.md#1)" in page
    assert "> - The schedule is daily — Alex, 2026-11-30" in page
    assert "Backup\\'s" not in disputed
    assert "Non\\-Root" not in disputed

    recent = (output / "recent.md").read_text(encoding="utf-8")
    assert "- 2026-11-08 — Merge side content" in recent
    assert "  - [Merged page](knowledge/area/merged.md)" in recent
    assert "Add merged page" not in recent
    assert "- 2026-11-02 — Move the page" in recent
    renamed = next(line for line in recent.splitlines() if "Renamed current title" in line)
    assert renamed == "  - [Renamed current title](knowledge/area/renamed.md)"
    assert "knowledge/area/old.md" not in renamed
    deleted = next(line for line in recent.splitlines() if "gone.md" in line)
    assert deleted == "  - knowledge/area/gone.md"
    assert "- 2026-11-03 — Remove obsolete page" in recent
    assert "Record observation only" not in recent
    assert "Update a page with an observation" in recent


def test_export_recent_history_stops_at_selected_commit(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    commits = run_git(bare, "rev-list", "--reverse", "main").splitlines()
    selected_commit = commits[1]
    output = tmp_path / "site-at-commit"

    result = kb(
        "export",
        str(output),
        "--git-dir",
        str(bare),
        "--root",
        str(archive),
        "--commit",
        selected_commit,
    )

    assert result.returncode == 0, result.stderr
    recent = (output / "recent.md").read_text(encoding="utf-8")
    assert "Move the page" in recent
    assert "Remove obsolete page" not in recent


def test_export_is_repeatable_and_force_removes_only_exported_files(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    output = tmp_path / "site"
    args = (str(output), "--git-dir", str(bare), "--root", str(archive))

    first = kb("export", *args)
    assert first.returncode == 0, first.stderr
    original = {
        path.relative_to(output).as_posix(): path.read_bytes()
        for path in sorted(output.rglob("*"))
        if path.is_file()
    }
    second = kb("export", *args, "--force")

    assert second.returncode == 0, second.stderr
    current = {
        path.relative_to(output).as_posix(): path.read_bytes()
        for path in sorted(output.rglob("*"))
        if path.is_file()
    }
    assert current == original
    asset = "knowledge/area/diagram.bin"
    (archive / asset).unlink()
    updated = kb("export", *args, "--force")
    assert updated.returncode == 0, updated.stderr
    assert not (output / asset).exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
def test_force_preserves_existing_modes_and_uses_defaults_for_new_paths(
    tmp_path: Path, kb: Kb
) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    output = tmp_path / "site"
    args = (str(output), "--git-dir", str(bare), "--root", str(archive))
    first = kb("export", *args)
    assert first.returncode == 0, first.stderr
    output.chmod(0o750)
    area = output / "knowledge" / "area"
    area.chmod(0o700)
    page = area / "page.md"
    page.chmod(0o600)
    new_area = archive / "knowledge" / "new-area"
    new_area.mkdir()
    (new_area / "new.md").write_text("# New page\n", encoding="utf-8")

    previous_umask = os.umask(0o022)
    try:
        replaced = kb("export", *args, "--force")
    finally:
        os.umask(previous_umask)

    assert replaced.returncode == 0, replaced.stderr
    assert stat.S_IMODE(output.stat().st_mode) == 0o750
    assert stat.S_IMODE(area.stat().st_mode) == 0o700
    assert stat.S_IMODE(page.stat().st_mode) == 0o600
    exported_area = output / "knowledge" / "new-area"
    assert stat.S_IMODE(exported_area.stat().st_mode) == 0o755
    assert stat.S_IMODE((exported_area / "new.md").stat().st_mode) == 0o644


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="requires unprivileged POSIX permissions"
)
def test_force_reports_backup_that_cannot_be_removed(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    output = tmp_path / "site"
    args = (str(output), "--git-dir", str(bare), "--root", str(archive))
    first = kb("export", *args)
    assert first.returncode == 0, first.stderr
    (output / "knowledge" / "area").chmod(0o555)

    try:
        replaced = kb("export", *args, "--force")
        (backup,) = tmp_path.glob("kb-export-previous-*")
        assert replaced.returncode == 0, replaced.stderr
        assert f"cannot remove previous export at {backup}" in replaced.stderr
        assert "Permission denied" in replaced.stderr
        assert (output / "knowledge" / "area" / "page.md").is_file()
    finally:
        for tree in (output, *tmp_path.glob("kb-export-previous-*")):
            area = tree / "knowledge" / "area"
            if area.is_dir():
                area.chmod(0o755)


def test_force_preserves_unexpected_missing_and_changed_paths(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    output = tmp_path / "site"
    args = (str(output), "--git-dir", str(bare), "--root", str(archive))
    first = kb("export", *args)
    assert first.returncode == 0, first.stderr
    marker = (output / ".kb-export").read_bytes()
    (output / "manual-notes.txt").write_text("My notes.", encoding="utf-8")
    (output / "empty-directory").mkdir()
    (output / "index.md").write_text("My index.", encoding="utf-8")
    (output / "disputed.md").unlink()
    for index in range(10):
        (output / f"zz-{index}.txt").touch()

    refused = kb("export", *args, "--force")

    assert refused.returncode == 1
    assert refused.stderr.splitlines()[1:] == [
        "  missing: disputed.md",
        "  unexpected: empty-directory",
        "  changed: index.md",
        "  unexpected: manual-notes.txt",
        *(f"  unexpected: zz-{index}.txt" for index in range(6)),
    ]
    assert (output / ".kb-export").read_bytes() == marker
    assert (output / "manual-notes.txt").read_text(encoding="utf-8") == "My notes."
    assert (output / "index.md").read_text(encoding="utf-8") == "My index."
    assert not (output / "disputed.md").exists()


def test_force_refuses_an_old_marker_and_names_manual_removal(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    output = tmp_path / "site"
    output.mkdir()
    marker = output / ".kb-export"
    marker.write_text("kb export tree\n", encoding="utf-8")
    notes = output / "manual-notes.txt"
    notes.write_text("My notes.", encoding="utf-8")

    refused = kb("export", str(output), "--git-dir", str(bare), "--root", str(archive), "--force")

    assert refused.returncode == 1
    assert "has no inventory" in refused.stderr
    assert f"Remove {output} by hand once" in refused.stderr
    assert notes.read_text(encoding="utf-8") == "My notes."
    assert marker.read_text(encoding="utf-8") == "kb export tree\n"


def test_nonempty_output_without_force_is_refused_without_writing(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    output = tmp_path / "occupied"
    output.mkdir()
    sentinel = output / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    result = kb(
        "export",
        str(output),
        "--root",
        str(archive),
        "--git-dir",
        str(bare),
    )

    assert result.returncode == 1
    assert "not empty" in result.stderr
    assert list(output.iterdir()) == [sentinel]


def test_export_allows_a_destination_inside_home(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    home = kb.home
    output = home / "site"

    result = kb(
        "export",
        str(output),
        "--root",
        str(archive),
        "--git-dir",
        str(bare),
        env={"HOME": str(home)},
    )

    assert result.returncode == 0, result.stderr
    assert (output / ".kb-export").is_file()


def test_force_refuses_an_unmarked_directory_without_deleting_files(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    output = tmp_path / "victim"
    output.mkdir()
    sentinel = output / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    result = kb(
        "export",
        str(output),
        "--root",
        str(archive),
        "--git-dir",
        str(bare),
        "--force",
    )

    assert result.returncode == 1
    assert "without a valid .kb-export marker" in result.stderr
    assert sentinel.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("configured_by", ["environment", "config"], ids=["KB_CONTENT", "config"])
def test_explicit_root_still_protects_the_configured_content_root(
    tmp_path: Path, kb: Kb, configured_by: str
) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    configured_root = tmp_path / "configured-content"
    configured_root.mkdir()
    sentinel = configured_root / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")
    environment: dict[str, str | None]
    if configured_by == "config":
        kb.config_file.parent.mkdir(parents=True, exist_ok=True)
        kb.config_file.write_text(f'content = "{configured_root}"\n', encoding="utf-8")
        environment = {"KB_CONTENT": None}
    else:
        environment = {"KB_CONTENT": str(configured_root)}

    result = kb(
        "export",
        str(configured_root),
        "--root",
        str(archive),
        "--git-dir",
        str(bare),
        "--force",
        env=environment,
    )

    assert result.returncode == 1
    assert "overlaps a protected directory" in result.stderr
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_export_lists_skipped_symlinks_on_stderr(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    observations = archive / "observations" / "archived"
    observations.mkdir(parents=True)
    target = observations / "secret.md"
    target.write_text("Secret observation.\n", encoding="utf-8")
    knowledge_area = archive / "knowledge" / "area"
    (knowledge_area / "assets").mkdir()
    (knowledge_area / "secret.md").symlink_to(target)
    (knowledge_area / "linked-directory").symlink_to(
        knowledge_area / "assets", target_is_directory=True
    )
    (knowledge_area / "dangling.md").symlink_to(knowledge_area / "missing.md")

    result = kb(
        "export",
        str(tmp_path / "site"),
        "--root",
        str(archive),
        "--git-dir",
        str(bare),
    )

    assert result.returncode == 0, result.stderr
    assert "skipped symlink: knowledge/area/secret.md (outside the exported areas)" in result.stderr
    assert "skipped symlink: knowledge/area/linked-directory (a directory)" in result.stderr
    assert "skipped symlink: knowledge/area/dangling.md (dangling)" in result.stderr
    assert not (tmp_path / "site/knowledge/area/secret.md").exists()
    assert not (tmp_path / "site/knowledge/area/linked-directory").exists()
    assert not (tmp_path / "site/knowledge/area/dangling.md").exists()


def test_malformed_conflict_is_listed_without_stopping_export(tmp_path: Path, kb: Kb) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    question = archive / "questions" / "open" / "malformed.md"
    question.write_text(
        "---\ntitle: Malformed question\nkind: conflict\n"
        "target: knowledge/area/page.md#same\n"
        "conflict: |\n  Detail that must not become part of the title\n"
        "claims: invalid\n---\n\nQuestion body.\n",
        encoding="utf-8",
    )

    result = kb(
        "export",
        str(tmp_path / "site"),
        "--root",
        str(archive),
        "--git-dir",
        str(bare),
    )

    assert result.returncode == 0, result.stderr
    disputed = (tmp_path / "site/disputed.md").read_text(encoding="utf-8")
    assert "## Malformed question" in disputed
    assert "Detail that must not become part of the title" not in disputed
    assert "Malformed question: questions/open/malformed.md" in disputed
    assert "questions/open/malformed.md" in result.stderr
    assert "> [!warning] Disputed: Malformed question" not in (
        tmp_path / "site/knowledge/area/page.md"
    ).read_text(encoding="utf-8")


def test_unclosed_conflict_front_matter_is_listed_without_stopping_export(
    tmp_path: Path, kb: Kb
) -> None:
    _, bare, archive = make_export_repository(tmp_path)
    question = archive / "questions" / "open" / "unclosed.md"
    question.write_text(
        "---\ntitle: Unclosed question\nkind: conflict\n"
        "target: knowledge/area/page.md#same\nclaims:\n  - invalid\n",
        encoding="utf-8",
    )

    result = kb(
        "export",
        str(tmp_path / "site"),
        "--root",
        str(archive),
        "--git-dir",
        str(bare),
    )

    assert result.returncode == 0, result.stderr
    disputed = (tmp_path / "site/disputed.md").read_text(encoding="utf-8")
    assert "## Unclosed question" in disputed
    assert "Malformed question: questions/open/unclosed.md — front matter is unclosed" in disputed
    assert (
        "malformed conflict question questions/open/unclosed.md: front matter is unclosed"
        in result.stderr
    )


def test_export_command_help_and_usage(kb: Kb) -> None:
    help_result = kb("export", "--help")
    usage_result = kb("export")

    assert (
        "Usage: kb export DIR [--git-dir BARE] [--root CONTENT] [--commit SHA] [--force]"
        in help_result.stdout
    )
    assert usage_result.returncode == 1
    assert "Usage: kb export DIR" in usage_result.stderr


def test_export_defaults_to_the_configured_content_worktree(tmp_path: Path, git_kb: Kb) -> None:
    output = tmp_path / "site"

    result = git_kb("export", str(output))

    assert result.returncode == 0, result.stderr
    assert "Import the content fixture" in (output / "recent.md").read_text(encoding="utf-8")
    assert (output / "knowledge/infra/nas.md").is_file()
