"""Locators: the names kb prints and accepts.

A locator is PATH or PATH#FRAGMENT. The fragment is "title" (the front
matter title), "top" (the body before the first H2), "N" (the Nth H2 with
its H3s), or "N.M" (the Mth H3 under the Nth H2). Observation sections
also accept heading slugs. The corpus module resolves PATH on the file
system. This module parses locators, selects text, and formats headers.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import PurePosixPath

from kb.meta import ArticleMeta
from kb.model import Document, Section
from kb.model import heading as parse_heading

NUMBERED = re.compile(r"[0-9]+(?:\.[0-9]+)?")

_NON_SLUG = re.compile(r"[^A-Za-z0-9 _-]")
_WHITESPACE = re.compile(r"[ \t\f\v]+")
_HYPHENS = re.compile(r"-+")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


@dataclass(frozen=True)
class Locator:
    """PATH as typed, and the fragment (None for the whole file)."""

    path: str
    fragment: str | None


@dataclass(frozen=True)
class Selection:
    """The text a fragment names: its heading, its lines, and its section if it has one."""

    heading: str
    lines: tuple[str, ...]
    section: Section | None


def parse_locator(text: str) -> Locator:
    """Split a locator at its first "#". Numbered fragments lose leading zeros."""
    path, separator, fragment = text.partition("#")
    if not separator:
        return Locator(path, None)
    if NUMBERED.fullmatch(fragment):
        fragment = ".".join(part.lstrip("0") or "0" for part in fragment.split("."))
    return Locator(path, fragment)


def lower_heading(heading: str) -> str:
    """Lowercase ASCII letters for matching Markdown heading anchors."""
    return heading.translate(_ASCII_LOWER)


def legacy_heading_slug(heading: str) -> str:
    """The ASCII slug accepted in existing observation locators and local links."""
    slug = _NON_SLUG.sub("", lower_heading(heading))
    slug = _WHITESPACE.sub("-", slug)
    return _HYPHENS.sub("-", slug).strip("-")


def heading_slug(heading: str) -> str:
    """Convert heading text to a GitHub-style anchor before handling duplicates."""
    return "".join(
        character
        for character in heading.lower()
        if character in " -"
        or unicodedata.category(character)[0] in "LM"
        or unicodedata.category(character) in {"Nd", "Nl", "Pc"}
    ).replace(" ", "-")


def _visible_headings(document: Document) -> list[tuple[int, str]]:
    """Line index and text of every body heading outside fences and metadata comments."""
    hidden = document.fenced_lines | {
        index
        for comment in document.metadata_comments
        if comment.closed
        for index in range(comment.span.start, comment.span.end)
    }
    found: list[tuple[int, str]] = []
    for index in range(document.body_start, len(document.lines)):
        if index in hidden:
            continue
        heading = parse_heading(document.lines[index])
        if heading is not None:
            found.append((index, heading[1]))
    return found


def heading_slugs(document: Document) -> set[str]:
    """The GitHub-style anchors of every heading level, before duplicate suffixes."""
    return {heading_slug(text) for _, text in _visible_headings(document)}


def section_slugs(document: Document) -> dict[str, str]:
    """Map numbered sections to unique heading anchors in document order."""
    keys = {section.start: section.key for section in document.sections}
    occurrences: Counter[str] = Counter()
    slugs: dict[str, str] = {}
    for index, text in _visible_headings(document):
        base = heading_slug(text)
        anchor = base
        while anchor in occurrences:
            occurrences[base] += 1
            anchor = f"{base}-{occurrences[base]}"
        occurrences[anchor] = 0
        if base and index in keys:
            slugs[keys[index]] = anchor
    return slugs


def display_title(document: Document) -> str:
    """The title a header or listing shows: the front matter title, else the H1, else the file name."""
    return document.title or document.h1 or PurePosixPath(document.path).stem


def outline(document: Document) -> list[str]:
    """One locator line for the title, then one for each H2 and each H3 indented under it."""
    lines: list[str] = []
    if document.title:
        lines.append(f"{document.path}#title | {document.title}")
    for section in document.sections:
        indent = "  " if section.level == 3 else ""
        lines.append(f"{indent}{document.path}#{section.key} | {section.heading}")
    return lines


def select(document: Document, fragment: str) -> Selection | None:
    """The text the fragment names, or None when the document has no such part."""
    if fragment == "title":
        title = document.title
        return None if title is None else Selection(title, (title,), None)
    if fragment == "top":
        return Selection(document.h1 or document.title or "", document.top_lines(), None)
    section = document.section(fragment)
    if section is None and document.path.startswith("observations/") and fragment:
        slug = lower_heading(fragment)
        section = next(
            (item for item in document.sections if legacy_heading_slug(item.heading) == slug),
            None,
        )
    if section is None:
        return None
    return Selection(section.heading, document.section_lines(section), section)


def header(locator: str, heading: str, status: str | None) -> str:
    """The line before a block: locator, heading, and, for curated files, status."""
    parts = [locator, heading]
    if status is not None:
        parts.append(status)
    return " | ".join(parts)


def article_header(document: Document, locator: str, heading: str, section: Section | None) -> str:
    """Show article or source metadata and the oldest as-of date in the selected prose."""
    article = ArticleMeta.read(document, section)
    if document.path.startswith("sources/"):
        label, value = "source, synced", article.synced
    else:
        label, value = "updated", article.updated

    if isinstance(value, date):
        status = f"{label} {value.isoformat()}"
    elif value is None:
        status = "updated unknown" if label == "updated" else "unknown"
    else:
        status = "invalid"
    if article.conflict == "unresolved":
        status += ", conflict"
    if section is not None or locator.endswith("#top"):
        oldest = document.oldest_as_of(section)
        if oldest is not None:
            status += f" | as of {oldest.isoformat()}"
    return header(locator, heading, status)


def block(head: str, lines: Sequence[str]) -> str:
    """A header and its lines, ending with a newline."""
    return "\n".join([head, *lines]) + "\n"
