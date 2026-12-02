"""Proposal target paths, which stay outside the content repository."""

import unicodedata
from pathlib import Path, PureWindowsPath

CONTENT_AREAS = ("knowledge", "sources", "observations", "questions")
ACCEPTED_FORMS = "an absolute path, a ~/ path, or REPO:PATH"


class InvalidTarget(ValueError):
    """A proposal target is blank, unsafe, or inside the content repository."""


def validate_target(value: str | None, content_root: Path, *, home: Path | None = None) -> str:
    """Validate a stored proposal target without requiring its destination to exist."""
    if value is None or not value.strip():
        raise InvalidTarget(f"target is blank; use {ACCEPTED_FORMS}")
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise InvalidTarget("target contains a control character")
    path_segments = value.replace("\\", "/").split("/")
    repository_segments = value.rpartition(":")[2].replace("\\", "/").split("/")
    if ".." in path_segments or ".." in repository_segments:
        raise InvalidTarget("target must not contain '..' components")

    home_path = Path.home() if home is None else home
    target_path = _target_path(value, home_path)
    if target_path is None:
        raise InvalidTarget(f"target must be {ACCEPTED_FORMS}")

    root = content_root.resolve()
    try:
        resolved = target_path.resolve(strict=False)
        protected = tuple((root / area).resolve(strict=False) for area in CONTENT_AREAS)
    except (OSError, RuntimeError, ValueError) as error:
        raise InvalidTarget(f"target path cannot be resolved: {error}") from error

    if any(_is_under(resolved, area) for area in protected):
        raise InvalidTarget("target resolves under the content repository's content areas")
    if _is_under(resolved, root) and resolved != (root / "AGENTS.md").resolve(strict=False):
        raise InvalidTarget("target must be outside the content repository except root AGENTS.md")
    return value


def _target_path(value: str, home: Path) -> Path | None:
    """Expand a target form for validation while leaving its stored spelling untouched."""
    repository, separator, relative = value.rpartition(":")
    if separator and _is_absolute_or_home(repository):
        if (
            not relative
            or relative.startswith(("/", "\\"))
            or PureWindowsPath(relative).is_absolute()
        ):
            return None
        return _expand_home(repository, home) / relative
    if value.startswith("~/"):
        return home / value[2:]
    if Path(value).is_absolute():
        return Path(value)
    return None


def _is_absolute_or_home(value: str) -> bool:
    return value.startswith("~/") or Path(value).is_absolute()


def _expand_home(value: str, home: Path) -> Path:
    return home / value[2:] if value.startswith("~/") else Path(value)


def _is_under(path: Path, directory: Path) -> bool:
    """Whether a resolved path equals or descends from a directory."""
    return path == directory or path.is_relative_to(directory)
