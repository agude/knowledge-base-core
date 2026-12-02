"""Normalize and compare contexts under the curated knowledge areas."""

import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from kb import corpus
from kb.errors import KbError

AREAS = ("knowledge", "sources")
_DRIVE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class _Resolution:
    """The resolved content path, or whether a path reaches outside the repository."""

    path: str | None
    external: bool = False


class ContentPaths(Protocol):
    """The snapshot path operations needed to normalize a context."""

    def markdown_files(self, under: str = "knowledge") -> list[str]: ...
    def resolve(self, path: str) -> str: ...
    def is_file(self, path: str) -> bool: ...


class ContextResolver:
    """Resolve contexts and Markdown locators against one content snapshot."""

    def __init__(self, content: ContentPaths) -> None:
        self.content = content
        self.markdown = frozenset(content.markdown_files("."))

    def canonical_area(self, value: str | None) -> str | None:
        """Resolve a stored context, keeping a safe literal for a missing path."""
        if value is None:
            return None
        try:
            normalized = _normalize(value, "context")
            resolution = _resolve_in_content(self.content, normalized, self.markdown)
        except (KbError, OSError):
            return None
        if resolution.external:
            return None
        if resolution.path is not None:
            return resolution.path if is_area_path(resolution.path) else None
        literal = _literal_area(normalized)
        return literal if is_area_path(literal) else None

    def storage_area(self, value: str, who: str) -> str:
        """Resolve a supplied context against the snapshot, or preserve its area path."""
        normalized = _normalize(value, who)
        resolution = _resolve_in_content(self.content, normalized, self.markdown)
        if resolution.external or resolution.path is None:
            if "/" not in normalized:
                matches = sorted(
                    path
                    for path in self.markdown
                    if path.rsplit("/", 1)[-1] == normalized and is_area_path(path)
                )
                if len(matches) > 1:
                    listing = [f'{who}: "{value}" matches {len(matches)} files:']
                    listing.extend(f"  {path}" for path in matches)
                    raise KbError("\n".join(listing))
            return _literal_area(normalized)
        if not is_area_path(resolution.path):
            raise KbError(f"{who}: context must be under knowledge/ or sources/")
        return resolution.path

    def context_resolves(self, value: str | None) -> bool:
        """Whether a context names an indexed file or a Markdown-backed area."""
        area = self.canonical_area(value)
        if area is None:
            return False
        try:
            resolved = self.content.resolve(area)
        except (ValueError, RuntimeError):
            return False
        if not is_area_path(resolved):
            return False
        if resolved in AREAS or self.content.is_file(resolved):
            return True
        prefix = resolved.rstrip("/") + "/"
        return any(path.startswith(prefix) for path in self.markdown)

    def nearest_area(self, value: str | None) -> str | None:
        """Find the nearest indexed parent area for a missing context."""
        target = self.canonical_area(value)
        if target is None:
            return None
        parts = target.split("/")
        while len(parts) > 1:
            parts.pop()
            candidate = "/".join(parts)
            if candidate in AREAS or self.content.is_file(candidate):
                return candidate
            prefix = candidate.rstrip("/") + "/"
            if any(path.startswith(prefix) for path in self.markdown):
                return candidate
        return None

    def canonical_file(
        self,
        value: str,
        *,
        allowed_areas: Sequence[str],
        default_area: str,
        who: str,
    ) -> str | None:
        """Resolve a Markdown file path or unique basename within allowed areas."""
        normalized = _normalize(value, who)
        candidates = [normalized]
        if not any(_under(normalized, area) for area in allowed_areas):
            candidates.append(f"{default_area}/{normalized}")
        for candidate in candidates:
            resolved = self._resolve_file_candidate(candidate, allowed_areas)
            if resolved is not None:
                return resolved
        if "/" in normalized:
            return None

        matches = sorted(
            {
                resolved
                for path in self._listed_files(allowed_areas)
                if path.rsplit("/", 1)[-1] == normalized
                if (resolved := self._resolve_file_candidate(path, allowed_areas)) is not None
            }
        )
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            listing = [f'{who}: "{value}" matches {len(matches)} files:']
            listing.extend(f"  {path}" for path in matches)
            raise KbError("\n".join(listing))
        return None

    def _listed_files(self, allowed_areas: Sequence[str]) -> set[str]:
        """List eligible files, including pending copies under their archived locators."""
        found = {
            path for path in self.markdown if any(_under(path, area) for area in allowed_areas)
        }
        if "observations/archived" in allowed_areas:
            found.update(
                "observations/archived/" + path.removeprefix("observations/pending/")
                for path in self.markdown
                if path.startswith("observations/pending/")
            )
        return found

    def _resolve_file_candidate(self, candidate: str, allowed_areas: Sequence[str]) -> str | None:
        try:
            resolved = self.content.resolve(candidate)
        except (ValueError, RuntimeError):
            return None
        if (
            any(_under(resolved, area) for area in allowed_areas)
            and resolved.endswith(".md")
            and self.content.is_file(resolved)
        ):
            return resolved
        if candidate.startswith("observations/archived/"):
            pending = "observations/pending/" + candidate.removeprefix("observations/archived/")
            try:
                fallback = self.content.resolve(pending)
            except (ValueError, RuntimeError):
                return None
            if fallback.startswith("observations/") and self.content.is_file(fallback):
                return candidate
        return None


def for_storage(root: Path, value: str, who: str) -> str:
    """Normalize a supplied context and keep it content-relative when it resolves safely."""
    normalized = _normalize(value, who)
    resolution = _resolve_existing(root, normalized, who)
    if resolution.external:
        return _literal_area(normalized)
    if resolution.path is None:
        return _literal_area(normalized)
    if not is_area_path(resolution.path):
        raise KbError(f"{who}: context must be under knowledge/ or sources/")
    return resolution.path


def canonical_area(root: Path, value: str | None) -> str | None:
    """Resolve a stored context for comparison; unsafe or ambiguous values do not match."""
    if value is None:
        return None
    try:
        normalized = _normalize(value, "context")
        resolution = _resolve_existing(root, normalized, "context")
    except (KbError, OSError):
        return None
    if resolution.external:
        return None
    if resolution.path is not None:
        return resolution.path if is_area_path(resolution.path) else None
    literal = _literal_area(normalized)
    return literal if is_area_path(literal) else None


def _resolve_in_content(
    content: ContentPaths, normalized: str, markdown: Collection[str]
) -> _Resolution:
    """Resolve a context against a staged snapshot rather than the worktree."""
    for candidate in (normalized, f"knowledge/{normalized}"):
        try:
            resolved = content.resolve(candidate)
        except (ValueError, RuntimeError):
            continue
        if not is_area_path(resolved):
            continue
        if (
            resolved in AREAS
            or content.is_file(resolved)
            or any(path.startswith(resolved.rstrip("/") + "/") for path in markdown)
        ):
            return _Resolution(resolved)
    if "/" not in normalized:
        matches = [
            path
            for path in markdown
            if path.rsplit("/", 1)[-1] == normalized and is_area_path(path)
        ]
        if len(matches) == 1:
            return _Resolution(matches[0])
    return _Resolution(None)


def _under(path: str, area: str) -> bool:
    """Whether path is an area root or one of its descendants."""
    return path == area or path.startswith(area + "/")


def is_area_path(path: str) -> bool:
    """Whether a content-relative path is knowledge/ or sources/, on component boundaries."""
    return any(path == area or path.startswith(area + "/") for area in AREAS)


def overlaps(first: str, second: str) -> bool:
    """Whether either normalized area path is the same as or an ancestor of the other."""
    return first == second or first.startswith(second + "/") or second.startswith(first + "/")


def _normalize(value: str, who: str) -> str:
    """Validate relative path text, normalize separators, and collapse dot components."""
    if not value or not value.strip():
        raise KbError(f"{who}: context must not be blank")
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise KbError(f"{who}: context must not contain control characters")
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE.match(normalized):
        raise KbError(f"{who}: context must be a relative path")
    if "#" in normalized:
        raise KbError(f"{who}: context must not contain a fragment")
    components = normalized.split("/")
    if ".." in components:
        raise KbError(f"{who}: context must not contain .. components")
    path = "/".join(component for component in components if component not in ("", "."))
    if not path:
        raise KbError(f"{who}: context must not be blank")
    return path


def _resolve_existing(root: Path, normalized: str, who: str) -> _Resolution:
    """Resolve content-relative, knowledge-relative, and unique filename forms."""
    for candidate in (normalized, f"knowledge/{normalized}"):
        target = root / candidate
        try:
            resolved = target.resolve(strict=False)
        except (OSError, RuntimeError):
            return _Resolution(None, external=True)
        if not resolved.is_relative_to(root):
            return _Resolution(None, external=True)
        if target.exists():
            return _Resolution(resolved.relative_to(root).as_posix())

    if "/" in normalized:
        return _Resolution(None)
    try:
        path = corpus.resolve_path(root, normalized, who)
    except KbError as error:
        if "resolves outside the content repository" in str(error):
            return _Resolution(None, external=True)
        raise
    return _Resolution(path)


def _literal_area(normalized: str) -> str:
    """Keep an explicit knowledge/sources path, or treat a shorthand as knowledge-relative."""
    if is_area_path(normalized):
        return normalized
    return f"knowledge/{normalized}"
