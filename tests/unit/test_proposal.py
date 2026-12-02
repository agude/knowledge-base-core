"""Tests for proposal target forms and content-repository exclusion."""

from pathlib import Path

import pytest

from kb import proposal


@pytest.mark.parametrize(
    ("target", "relative_to_home"),
    [
        pytest.param("~/Projects/other/AGENTS.md", True, id="tilde-path"),
        pytest.param("/tmp/other/AGENTS.md", False, id="absolute-path"),
        pytest.param("~/Projects/other:AGENTS.md", True, id="tilde-repository-path"),
        pytest.param("/tmp/other:src/module.py", False, id="absolute-repository-path"),
    ],
)
def test_accepts_external_target_forms_without_expanding_tilde(
    tmp_path: Path, target: str, relative_to_home: bool
) -> None:
    content_root = tmp_path / "content"
    home = tmp_path / "home"
    content_root.mkdir()
    home.mkdir()

    stored = proposal.validate_target(target, content_root, home=home)

    assert stored == target
    if relative_to_home:
        expanded = home / target.removeprefix("~/").replace(":", "/")
        assert not expanded.exists()


@pytest.mark.parametrize(
    ("target", "message"),
    [
        pytest.param("", "blank", id="empty"),
        pytest.param("   ", "blank", id="whitespace-only"),
        pytest.param("docs/AGENTS.md", "absolute path", id="bare-relative"),
        pytest.param("~/Projects/../AGENTS.md", "'..'", id="tilde-traversal"),
        pytest.param("/tmp/../AGENTS.md", "'..'", id="absolute-traversal"),
        pytest.param("~/Projects/other:../AGENTS.md", "'..'", id="repo-traversal"),
        pytest.param("~/Projects/other/AGENTS.md\n", "control character", id="newline"),
        pytest.param("~/Projects/other/AGENTS.md\x1b", "control character", id="escape"),
        pytest.param("~other/AGENTS.md", "absolute path", id="named-home-relative"),
    ],
)
def test_refuses_invalid_target_forms(tmp_path: Path, target: str, message: str) -> None:
    content_root = tmp_path / "content"
    content_root.mkdir()

    with pytest.raises(proposal.InvalidTarget, match=message):
        proposal.validate_target(target, content_root, home=tmp_path / "home")


@pytest.mark.parametrize("area", proposal.CONTENT_AREAS)
def test_refuses_absolute_targets_in_content_areas(tmp_path: Path, area: str) -> None:
    content_root = tmp_path / "content"
    content_root.mkdir()
    target = content_root / area / "nested" / "AGENTS.md"

    with pytest.raises(proposal.InvalidTarget, match="content areas"):
        proposal.validate_target(str(target), content_root)


def test_refuses_other_content_root_files_but_allows_root_agents(tmp_path: Path) -> None:
    content_root = tmp_path / "content"
    content_root.mkdir()

    with pytest.raises(proposal.InvalidTarget, match="outside the content repository"):
        proposal.validate_target(str(content_root / "README.md"), content_root)

    assert proposal.validate_target(str(content_root / "AGENTS.md"), content_root) == str(
        content_root / "AGENTS.md"
    )


def test_refuses_tilde_and_symlink_aliases_into_content_areas(tmp_path: Path) -> None:
    content_root = tmp_path / "content"
    (content_root / "knowledge").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "knowledge-link").symlink_to(content_root / "knowledge", target_is_directory=True)

    with pytest.raises(proposal.InvalidTarget, match="content areas"):
        proposal.validate_target("~/knowledge/page.md", content_root, home=content_root)
    with pytest.raises(proposal.InvalidTarget, match="content areas"):
        proposal.validate_target(str(outside / "knowledge-link" / "page.md"), content_root)


def test_repo_relative_target_follows_symlinks_for_content_checks(tmp_path: Path) -> None:
    content_root = tmp_path / "content"
    (content_root / "questions").mkdir(parents=True)
    repository_alias = tmp_path / "repo-link"
    repository_alias.symlink_to(content_root, target_is_directory=True)

    with pytest.raises(proposal.InvalidTarget, match="content areas"):
        proposal.validate_target(f"{repository_alias}:questions/open/AGENTS.md", content_root)
