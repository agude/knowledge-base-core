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


@pytest.mark.parametrize(
    ("target", "message"),
    [
        pytest.param(" /tmp/other.md", "leading or trailing whitespace", id="leading-space"),
        pytest.param("/tmp/other.md ", "leading or trailing whitespace", id="trailing-space"),
        pytest.param("~/", "below ~/", id="home-only"),
        pytest.param("~/Projects/../other:AGENTS.md", "'..'", id="repo-root-traversal"),
        pytest.param("~/Projects/foo:bar:AGENTS.md", "literal colon", id="colon-in-repo"),
        pytest.param("/tmp/a\u200e.md", "Unicode format", id="format-character"),
        pytest.param("/tmp/a\u2028.md", "Unicode format or line separator", id="line-separator"),
        pytest.param(
            "/tmp/a\u2029.md", "Unicode format or line separator", id="paragraph-separator"
        ),
        pytest.param("/" + "a" * 4096, "4096 characters", id="too-long"),
        pytest.param("/tmp/\udcff", "not valid UTF-8", id="non-utf8"),
    ],
)
def test_refuses_ambiguous_or_invalid_target_text(
    tmp_path: Path, target: str, message: str
) -> None:
    content_root = tmp_path / "content"
    content_root.mkdir()

    with pytest.raises(proposal.InvalidTarget, match=message):
        proposal.validate_target(target, content_root, home=tmp_path / "home")


@pytest.mark.parametrize(
    ("target", "flavor"),
    [
        pytest.param("/home/alex/project/AGENTS.md", "posix", id="posix-absolute"),
        pytest.param(r"C:\Users\alex\project\AGENTS.md", "windows", id="windows-absolute"),
    ],
)
@pytest.mark.parametrize("host_name", ["posix", "nt"], ids=["posix-host", "windows-host"])
def test_absolute_target_flavor_is_host_independent(
    target: str, flavor: proposal.PathFlavor, host_name: str
) -> None:
    assert proposal._absolute_flavor(target) == flavor
    assert proposal._target_flavor(target) == flavor
    assert proposal._flavor_matches_host(flavor, host_name) is (
        flavor == host_name.replace("nt", "windows")
    )


@pytest.mark.parametrize(
    "target",
    ["/tmp/outside/AGENTS.md", r"C:\outside\AGENTS.md"],
    ids=["posix-absolute", "windows-absolute"],
)
def test_accepts_absolute_syntax_from_either_path_flavor(tmp_path: Path, target: str) -> None:
    content_root = tmp_path / "content"
    content_root.mkdir()

    assert proposal.validate_target(target, content_root) == target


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


def test_refuses_case_swapped_content_root_paths_on_case_insensitive_filesystems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content_root = tmp_path / "Knowledge"
    (content_root / "knowledge").mkdir(parents=True)
    monkeypatch.setattr(proposal, "_case_insensitive_filesystem", lambda _root: True)

    with pytest.raises(proposal.InvalidTarget, match="content areas"):
        proposal.validate_target("~/knowledge/knowledge/x.md", content_root, home=tmp_path)


def test_repo_relative_target_follows_symlinks_for_content_checks(tmp_path: Path) -> None:
    content_root = tmp_path / "content"
    (content_root / "questions").mkdir(parents=True)
    repository_alias = tmp_path / "repo-link"
    repository_alias.symlink_to(content_root, target_is_directory=True)

    with pytest.raises(proposal.InvalidTarget, match="content areas"):
        proposal.validate_target(f"{repository_alias}:questions/open/AGENTS.md", content_root)
