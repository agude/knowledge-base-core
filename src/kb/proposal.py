"""Proposal target paths, which stay outside the content repository."""

import os
import unicodedata
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

CONTENT_AREAS = ("knowledge", "sources", "observations", "questions")
ACCEPTED_FORMS = "a POSIX or Windows absolute path, a ~/ path, or REPO:PATH"
MAX_TARGET_LENGTH = 4096
PathFlavor = Literal["posix", "windows", "home"]


class InvalidTarget(ValueError):
    """A proposal target is blank, unsafe, or inside the content repository."""


def validate_target(value: str | None, content_root: Path, *, home: Path | None = None) -> str:
    """Validate a stored proposal target without requiring its destination to exist."""
    if value is None or not value.strip():
        raise InvalidTarget(f"target is blank; use {ACCEPTED_FORMS}")
    if len(value) > MAX_TARGET_LENGTH:
        raise InvalidTarget(f"target exceeds {MAX_TARGET_LENGTH} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise InvalidTarget("target is not valid UTF-8") from error

    for character in value:
        category = unicodedata.category(character)
        if category == "Cc":
            raise InvalidTarget("target contains a control character")
        if category in {"Cf", "Zl", "Zp"}:
            raise InvalidTarget("target contains a Unicode format or line separator character")

    if value != value.strip():
        raise InvalidTarget("target must not have leading or trailing whitespace")
    if value == "~/":
        raise InvalidTarget("target must name a path below ~/ rather than ~/ itself")
    path_parts = value.replace("\\", "/").replace(":", "/").split("/")
    if ".." in path_parts:
        raise InvalidTarget("target must not contain '..' components")

    flavor = _target_flavor(value)
    if flavor is None:
        raise InvalidTarget(f"target must be {ACCEPTED_FORMS}")
    if not _flavor_matches_host(flavor, os.name):
        return value

    home_path = Path.home() if home is None else home
    target_path = _target_path(value, home_path)
    if target_path is None:
        raise InvalidTarget(f"target must be {ACCEPTED_FORMS}")

    try:
        root = content_root.resolve()
        resolved = target_path.resolve(strict=False)
        protected = tuple((root / area).resolve(strict=False) for area in CONTENT_AREAS)
        root_agents = (root / "AGENTS.md").resolve(strict=False)
        case_sensitive = not _case_insensitive_filesystem(root)
    except (OSError, RuntimeError, ValueError) as error:
        raise InvalidTarget(f"target path cannot be resolved: {error}") from error

    if any(_is_under(resolved, area, case_sensitive=case_sensitive) for area in protected):
        raise InvalidTarget("target resolves under the content repository's content areas")
    if _is_under(resolved, root, case_sensitive=case_sensitive) and not _same_path(
        resolved, root_agents, case_sensitive=case_sensitive
    ):
        raise InvalidTarget("target must be outside the content repository except root AGENTS.md")
    return value


def _target_flavor(value: str) -> PathFlavor | None:
    """The syntax flavor of a target, independent of the current host."""
    repository = _repository_target(value)
    if repository is not None:
        root, _ = repository
        return "home" if root.startswith("~/") else _absolute_flavor(root)
    if value.startswith("~/"):
        return "home"
    return _absolute_flavor(value)


def _repository_target(value: str) -> tuple[str, str] | None:
    """Split a repository-relative target, rejecting ambiguous or rooted paths."""
    root, separator, relative = value.rpartition(":")
    if not separator or not _is_absolute_or_home(root):
        return None
    if _repository_root_has_literal_colon(root):
        raise InvalidTarget("REPO:PATH does not support a literal colon in REPO")
    if not relative or relative.startswith(("/", "\\")) or PureWindowsPath(relative).is_absolute():
        raise InvalidTarget("REPO:PATH needs a relative PATH")
    return root, relative


def _is_absolute_or_home(value: str) -> bool:
    """Whether value is a supported repository-root form."""
    return value.startswith("~/") or _absolute_flavor(value) is not None


def _absolute_flavor(value: str) -> Literal["posix", "windows"] | None:
    """Recognize either absolute path syntax without consulting the host platform."""
    if PurePosixPath(value).is_absolute():
        return "posix"
    if PureWindowsPath(value).is_absolute():
        return "windows"
    return None


def _repository_root_has_literal_colon(root: str) -> bool:
    """Whether REPO has a colon other than the required Windows drive separator."""
    has_drive = len(root) >= 3 and root[0].isalpha() and root[1] == ":" and root[2] in "\\/"
    return ":" in (root[2:] if has_drive else root)


def _flavor_matches_host(flavor: PathFlavor, host_name: str) -> bool:
    """Whether a target can be resolved by this host's native Path implementation."""
    return flavor == "home" or (flavor == "windows") == (host_name == "nt")


def _target_path(value: str, home: Path) -> Path | None:
    """Expand a same-host target form while preserving the supplied spelling for storage."""
    repository = _repository_target(value)
    if repository is not None:
        root, relative = repository
        root_path = _expand_home(root, home) if root.startswith("~/") else Path(root)
        return root_path / _native_separators(relative)
    if value.startswith("~/"):
        return home / _native_separators(value[2:])
    return Path(value)


def _expand_home(value: str, home: Path) -> Path:
    """Expand a ~/ root for validation."""
    return home / _native_separators(value[2:]) if value.startswith("~/") else Path(value)


def _native_separators(value: str) -> str:
    """Treat either slash as a separator in relative parts of a recognized target."""
    return value.replace("\\", "/") if os.name != "nt" else value.replace("/", "\\")


def _case_insensitive_filesystem(directory: Path) -> bool:
    """Check whether a case-swapped spelling names the same directory."""
    try:
        identity = directory.stat()
    except OSError:
        return False

    for index in reversed(range(len(directory.parts))):
        part = directory.parts[index]
        swapped = _swap_case(part)
        if swapped is None:
            continue
        alternative = Path(*directory.parts[:index], swapped, *directory.parts[index + 1 :])
        try:
            alternative_identity = alternative.stat()
        except OSError:
            continue
        return (identity.st_dev, identity.st_ino) == (
            alternative_identity.st_dev,
            alternative_identity.st_ino,
        )
    return False


def _swap_case(value: str) -> str | None:
    """Change the case of one character, when the result is one character long."""
    for index, character in enumerate(value):
        swapped = character.swapcase()
        if len(swapped) == 1 and swapped != character:
            return value[:index] + swapped + value[index + 1 :]
    return None


def _is_under(path: Path, directory: Path, *, case_sensitive: bool = True) -> bool:
    """Whether a path equals or descends from a directory."""
    if case_sensitive:
        return path == directory or path.is_relative_to(directory)
    path_parts = tuple(part.casefold() for part in path.parts)
    directory_parts = tuple(part.casefold() for part in directory.parts)
    return path_parts[: len(directory_parts)] == directory_parts


def _same_path(path: Path, other: Path, *, case_sensitive: bool) -> bool:
    """Whether two path spellings identify the same path under the chosen case rule."""
    if case_sensitive:
        return path == other
    return tuple(part.casefold() for part in path.parts) == tuple(
        part.casefold() for part in other.parts
    )
