"""Normalize and compare contexts under the curated knowledge areas."""

import re
import unicodedata
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Protocol

from kb import corpus, footnotes, snapshot
from kb.errors import KbError

AREAS = ("knowledge", "sources")
_DRIVE = re.compile(r"^[A-Za-z]:")


class ContentPaths(Protocol):
    """The snapshot path operations needed to normalize a context."""

    def markdown_files(self, under: str = "knowledge") -> list[str]: ...
    def resolve(self, path: str) -> str: ...
    def is_file(self, path: str) -> bool: ...


class PathResolver:
    """Resolve contexts and Markdown locators against one content view."""

    def __init__(self, content: ContentPaths) -> None:
        self.content = content
        self.markdown = frozenset(content.markdown_files("."))

    def canonical_area(self, value: str | None) -> str | None:
        """Resolve a stored context, keeping a safe literal for a missing path."""
        if value is None:
            return None
        try:
            normalized = _normalize(value, "context")
            path = _resolve_context_path(self.content, normalized, self.markdown)
        except (KbError, OSError):
            return None
        if path is not None:
            return path if is_area_path(path) else None
        if "/" not in normalized and self._area_basename_matches(normalized):
            return None
        if _has_external_candidate(self.content, normalized):
            return None
        literal = _literal_area(normalized)
        return literal if is_area_path(literal) else None

    def storage_area(self, value: str, who: str) -> str:
        """Resolve a supplied context against the snapshot, or preserve its area path."""
        normalized = _normalize(value, who)
        path = _resolve_context_path(self.content, normalized, self.markdown)
        if path is None:
            matches = self._area_basename_matches(normalized)
            if matches:
                if len(matches) > 1:
                    raise corpus.ambiguous_path_error(value, matches, who)
                return matches[0]
            return _literal_area(normalized)
        if not is_area_path(path):
            raise KbError(f"{who}: context must be under knowledge/ or sources/")
        return path

    def _area_basename_matches(self, value: str) -> list[str]:
        """List curated Markdown files that exactly match a basename."""
        if "/" in value:
            return []
        return sorted(
            path
            for path in self.markdown
            if path.rsplit("/", 1)[-1] == value and is_area_path(path)
        )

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
        field: str,
        who: str,
    ) -> str | None:
        """Resolve a Markdown file path or unique basename within allowed areas."""
        normalized = _normalize_file_path(value, field, who)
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
            raise corpus.ambiguous_path_error(value, matches, who)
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
        if "observations/archived" in allowed_areas:
            fallback = footnotes.resolve_observation_path(self.content, candidate)
            if fallback is not None and fallback.startswith("observations/pending/"):
                return candidate
        return None


def for_storage(root: Path, value: str, who: str) -> str:
    """Normalize a supplied context and keep it content-relative when it resolves safely."""
    return PathResolver(snapshot.Worktree(root)).storage_area(value, who)


def canonical_area(root: Path, value: str | None) -> str | None:
    """Resolve a stored context for comparison; unsafe or ambiguous values do not match."""
    return PathResolver(snapshot.Worktree(root)).canonical_area(value)


def _resolve_context_path(
    content: ContentPaths, normalized: str, markdown: Collection[str]
) -> str | None:
    """Resolve a context in a worktree or content snapshot."""
    for candidate in (normalized, f"knowledge/{normalized}"):
        try:
            resolved = content.resolve(candidate)
        except (ValueError, RuntimeError):
            continue
        if (
            resolved in AREAS
            or content.is_file(resolved)
            or any(path.startswith(resolved.rstrip("/") + "/") for path in markdown)
        ):
            return resolved
    if "/" not in normalized:
        matches = [
            path
            for path in markdown
            if path.rsplit("/", 1)[-1] == normalized and is_area_path(path)
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def _has_external_candidate(content: ContentPaths, normalized: str) -> bool:
    """Whether either direct or knowledge-relative form escapes through a symlink."""
    for candidate in (normalized, f"knowledge/{normalized}"):
        try:
            content.resolve(candidate)
        except (ValueError, RuntimeError):
            return True
    return False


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


def _literal_area(normalized: str) -> str:
    """Keep an explicit knowledge/sources path, or treat a shorthand as knowledge-relative."""
    if is_area_path(normalized):
        return normalized
    return f"knowledge/{normalized}"


def _normalize_file_path(value: str, field: str, who: str) -> str:
    """Normalize a file locator while keeping traversal within its area."""
    if not value or not value.strip():
        raise KbError(f"{who}: {field} must not be blank")
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise KbError(f"{who}: {field} must not contain control characters")
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE.match(normalized):
        raise KbError(f"{who}: {field} must be a relative path")
    if "#" in normalized:
        raise KbError(f"{who}: {field} must not contain a fragment")

    components = [part for part in normalized.split("/") if part not in ("", ".")]
    boundary = next(
        (
            len(area.split("/"))
            for area in (*AREAS, "observations/archived", "observations/pending")
            if components[: len(area.split("/"))] == area.split("/")
        ),
        0,
    )
    resolved: list[str] = []
    for component in components:
        if component != "..":
            resolved.append(component)
            continue
        if len(resolved) <= boundary:
            raise KbError(f"{who}: {field} must stay within its area")
        resolved.pop()
    if not resolved:
        raise KbError(f"{who}: {field} must not be blank")
    return "/".join(resolved)
