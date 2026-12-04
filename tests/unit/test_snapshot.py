"""Publication snapshots resolve links and read blob bytes without using worktree targets."""

import subprocess
import sys
from pathlib import Path

import pytest

from kb import snapshot
from kb.errors import KbError

from .test_hook import ARTICLE, git, repo


def test_index_reads_binary_blobs_and_names_without_text_line_splitting(tmp_path: Path) -> None:
    name = "knowledge/café name.md" if sys.platform == "win32" else "knowledge/café\nname.md"
    files = {name: ARTICLE.encode(), "sources/raw.bin": b"\x00\xff\r\n"}
    root = repo(tmp_path / "content", files)
    (root / "sources/raw.bin").write_bytes(b"unstaged")

    content = snapshot.read_index(root)

    assert content.markdown_files() == [name]
    for name, data in files.items():
        assert content.read_bytes(name) == data


def test_index_keeps_content_subdirectory_paths_and_ignores_submodules(tmp_path: Path) -> None:
    root = repo(
        tmp_path / "repo",
        {"content/knowledge/a.md": ARTICLE.encode(), "outside.md": b"outside"},
    )
    head = git(root, "rev-parse", "HEAD").strip()
    git(root, "update-index", "--add", "--cacheinfo", f"160000,{head},content/knowledge/vendor.md")
    git(root, "commit", "-qm", "Add gitlink")

    contents = [
        snapshot.read_index(root / "content"),
        snapshot.read_head(root / "content", "hook"),
    ]

    for content in contents:
        assert content.markdown_files() == ["knowledge/a.md"]
        assert content.read_bytes("knowledge/a.md") == ARTICLE.encode()
        assert content.entry("knowledge/vendor.md") == ("160000", b"")
        assert not content.is_file("knowledge/vendor.md")
        assert not content.is_file("outside.md")


@pytest.mark.parametrize(
    ("target", "destination"),
    [
        ("questions/open/question.md", "../questions/open/question.md"),
        ("questions/open/space name.md", "../questions/open/space%20name.md"),
    ],
)
def test_candidate_search_uses_content_relative_paths_and_encoded_basenames(
    tmp_path: Path, target: str, destination: str
) -> None:
    root = repo(
        tmp_path / "repo",
        {
            "content/knowledge/referrer.md": (ARTICLE + f"\n[Question]({destination})\n").encode(),
            f"content/{target}": b"Question.\n",
            "outside/referrer.md": f"[Question]({destination})\n".encode(),
        },
    )
    content_root = root / "content"
    indexed = snapshot.read_index(content_root, lazy=True)
    baseline = snapshot.read_head(content_root, "hook", lazy=True)

    assert indexed.matching_markdown({target}) == ["knowledge/referrer.md"]
    assert baseline.matching_markdown({target}) == ["knowledge/referrer.md"]


def test_prefetch_blobs_loads_only_requested_paths(tmp_path: Path) -> None:
    first = ARTICLE.replace("Backups", "First").encode()
    second = ARTICLE.replace("Backups", "Second").encode()
    root = repo(
        tmp_path / "repo",
        {"knowledge/first.md": first, "knowledge/second.md": second},
    )
    content = snapshot.read_index(root, lazy=True)
    first_id = git(root, "rev-parse", "HEAD:knowledge/first.md").strip().encode("ascii")
    second_id = git(root, "rev-parse", "HEAD:knowledge/second.md").strip().encode("ascii")

    snapshot.prefetch_blobs(content, {"knowledge/first.md"})

    assert content._object_cache == {first_id: first}
    assert second_id not in content._object_cache


def test_unmerged_entries_are_not_a_valid_publication_snapshot(tmp_path: Path) -> None:
    root = repo(tmp_path / "repo", {"knowledge/a.md": ARTICLE.encode()})
    object_id = git(root, "rev-parse", "HEAD:knowledge/a.md").strip()
    subprocess.run(
        ["git", "update-index", "--index-info"],
        cwd=root,
        # Bytes keep Windows text mode from sending "a.md\r" as the path.
        input=f"100644 {object_id} 1\tknowledge/a.md\n".encode(),
        check=True,
    )

    with pytest.raises(KbError, match="unmerged index"):
        snapshot.read_index(root)


@pytest.mark.parametrize("lazy", [False, True])
def test_head_snapshot_uses_committed_bytes_and_content_relative_paths(
    tmp_path: Path, lazy: bool
) -> None:
    root = repo(tmp_path / "repo", {"content/knowledge/a.md": ARTICLE.encode(), "outside.md": b"x"})
    nested = root / "content"
    (nested / "knowledge/a.md").write_bytes(b"unstaged")

    baseline = snapshot.read_head(nested, "curate", lazy=lazy)

    assert baseline.markdown_files() == ["knowledge/a.md"]
    assert baseline.read_bytes("knowledge/a.md") == ARTICLE.encode()
    assert not baseline.is_file("outside.md")


def test_an_unborn_head_has_an_empty_baseline(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    assert snapshot.read_head(tmp_path, "hook").files == {}


def test_an_unreadable_head_is_not_an_empty_baseline(tmp_path: Path) -> None:
    root = repo(tmp_path / "repo", {"knowledge/a.md": ARTICLE.encode()})
    (root / ".git/HEAD").write_text("invalid head\n", encoding="utf-8")

    with pytest.raises(KbError, match="curate: cannot read publication baseline HEAD"):
        snapshot.read_head(root, "curate")
