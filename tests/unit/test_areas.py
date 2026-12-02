"""Normalization and safe comparison for question contexts."""

import shutil
from pathlib import Path

import pytest

from kb import areas, snapshot
from kb.errors import KbError

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "content"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    content = tmp_path / "content"
    shutil.copytree(FIXTURE, content)
    return content.resolve()


def resolver(root: Path) -> areas.PathResolver:
    return areas.PathResolver(snapshot.Worktree(root))


def test_resolves_content_relative_knowledge_relative_and_unique_names(root: Path) -> None:
    path_resolver = resolver(root)
    assert (
        path_resolver.storage_area("knowledge/infra/nas.md", "kb gap") == "knowledge/infra/nas.md"
    )
    assert path_resolver.storage_area("./infra/./nas.md/", "kb gap") == "knowledge/infra/nas.md"
    assert path_resolver.storage_area("nas.md", "kb gap") == "knowledge/infra/nas.md"
    assert path_resolver.storage_area(r"infra\nas.md", "kb gap") == "knowledge/infra/nas.md"


def test_retains_deleted_paths_without_inferring_a_new_target(root: Path) -> None:
    deleted = "knowledge/projects/shapez2/routing.md"
    moved = "knowledge/projects/shapez2/new-routing.md"
    path_resolver = resolver(root)
    assert path_resolver.storage_area(deleted, "kb gap") == deleted
    assert path_resolver.canonical_area(deleted) == deleted
    assert not areas.overlaps(deleted, moved)


def test_missing_shorthand_defaults_to_knowledge(root: Path) -> None:
    path_resolver = resolver(root)
    assert path_resolver.storage_area("future/area", "kb gap") == "knowledge/future/area"
    assert path_resolver.canonical_area("future/area") == "knowledge/future/area"


def test_ambiguous_stored_context_does_not_match_but_supplied_context_errors(root: Path) -> None:
    path_resolver = resolver(root)
    assert path_resolver.canonical_area("backups.md") is None
    with pytest.raises(KbError, match=r'"backups.md" matches 2 files'):
        path_resolver.storage_area("backups.md", "kb gap")


def test_out_of_area_context_paths_are_refused(root: Path) -> None:
    with pytest.raises(KbError, match="context must be under knowledge/ or sources/"):
        resolver(root).storage_area("observations/pending", "kb gap")


def test_archived_pending_fallback_requires_the_archived_area(root: Path) -> None:
    resolver = areas.PathResolver(snapshot.Worktree(root))

    assert (
        resolver.canonical_file(
            "observations/archived/20261024T094659-8d6fecbe.md",
            allowed_areas=("sources",),
            default_area="sources",
            field="claim source",
            who="gap",
        )
        is None
    )


def test_directory_and_markdown_contexts_are_distinct(root: Path) -> None:
    directory = root / "knowledge" / "infra" / "backups"
    directory.mkdir()
    path_resolver = resolver(root)
    directory_area = path_resolver.canonical_area("knowledge/infra/backups")
    article_area = path_resolver.canonical_area("knowledge/infra/backups.md")
    assert directory_area == "knowledge/infra/backups"
    assert article_area == "knowledge/infra/backups.md"
    assert not areas.overlaps(directory_area, article_area)


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "../outside",
        "knowledge/../outside",
        "/absolute",
        r"C:\outside",
        "file.md#2",
        "bad\x7fpath",
    ],
)
def test_rejects_invalid_supplied_context_text(root: Path, value: str) -> None:
    with pytest.raises(KbError):
        resolver(root).storage_area(value, "kb gap")


def test_internal_symlink_aliases_resolve_on_both_sides(root: Path) -> None:
    alias = root / "knowledge" / "infra-alias"
    alias.symlink_to(root / "knowledge" / "infra", target_is_directory=True)
    path_resolver = resolver(root)
    stored_context = path_resolver.canonical_area("knowledge/infra-alias")
    requested_scope = path_resolver.canonical_area("knowledge/infra")
    requested_alias = path_resolver.canonical_area("infra-alias")
    assert stored_context == "knowledge/infra"
    assert requested_scope == requested_alias == "knowledge/infra"
    assert areas.overlaps(stored_context, requested_alias)


def test_external_symlink_is_preserved_for_storage_but_never_matches(
    root: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("Private target content.\n", encoding="utf-8")
    link = root / "knowledge" / "external.md"
    try:
        link.symlink_to(outside)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks are unavailable")

    path_resolver = resolver(root)
    assert path_resolver.storage_area("knowledge/external.md", "kb gap") == "knowledge/external.md"
    assert path_resolver.canonical_area("knowledge/external.md") is None


def test_direct_file_contexts_do_not_list_all_markdown_files(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0
    original = snapshot.Worktree.markdown_files

    def count_listings(content: snapshot.Worktree, under: str = "knowledge") -> list[str]:
        nonlocal calls
        calls += 1
        return original(content, under)

    monkeypatch.setattr(snapshot.Worktree, "markdown_files", count_listings)
    path_resolver = resolver(root)

    assert path_resolver.canonical_area("knowledge/infra/nas.md") == "knowledge/infra/nas.md"
    assert calls == 0
    assert path_resolver.canonical_area("knowledge/infra") == "knowledge/infra"
    assert calls == 1
    assert path_resolver.canonical_area("knowledge/infra") == "knowledge/infra"
    assert calls == 1


def test_directory_context_checks_only_and_caches_its_subtree(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    original = snapshot.Worktree.markdown_files

    def record_listing(content: snapshot.Worktree, under: str = "knowledge") -> list[str]:
        calls.append(under)
        return original(content, under)

    monkeypatch.setattr(snapshot.Worktree, "markdown_files", record_listing)
    path_resolver = resolver(root)

    assert path_resolver.canonical_area("knowledge/infra") == "knowledge/infra"
    assert path_resolver.canonical_area("knowledge/infra") == "knowledge/infra"

    assert calls == ["knowledge/infra"]
