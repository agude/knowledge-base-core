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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import PurePosixPath

from kb.meta import ArticleMeta
from kb.model import Document, Section
from kb.model import heading as parse_heading

NUMBERED = re.compile(r"[0-9]+(?:\.[0-9]+)?")
LEGACY_PAGE_TARGETS = ("title", "top")

_NON_SLUG = re.compile(r"[^A-Za-z0-9 _-]")
_WHITESPACE = re.compile(r"[ \t\f\v]+")
_HYPHENS = re.compile(r"-+")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


@dataclass(frozen=True)
class Locator:
    """PATH as typed, and the fragment (None for the whole file)."""

    path: str
    fragment: str | None

    def __str__(self) -> str:
        return self.path if self.fragment is None else f"{self.path}#{self.fragment}"


@dataclass(frozen=True)
class Selection:
    """The text a fragment names: its heading, its lines, and its section if it has one."""

    heading: str
    lines: tuple[str, ...]
    section: Section | None
    start: int | None = None
    end: int | None = None


def parse_locator(text: str) -> Locator:
    """Split a locator at its first "#". Numbered fragments lose leading zeros."""
    path, separator, fragment = text.partition("#")
    if not separator:
        return Locator(path, None)
    if NUMBERED.fullmatch(fragment):
        fragment = ".".join(part.lstrip("0") or "0" for part in fragment.split("."))
    return Locator(path, fragment)


def archived_observation_locator(text: str) -> str | None:
    """Rewrite a pending observation locator to its archived path, preserving its fragment."""
    path, separator, fragment = text.partition("#")
    if not path.startswith("observations/pending/"):
        return None
    archived = "observations/archived/" + path.removeprefix("observations/pending/")
    return archived + (f"#{fragment}" if separator else "")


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


def section_slugs(document: Document) -> dict[str, str]:
    """Map numbered sections to unique heading anchors in document order."""
    anchors = heading_anchors(document)
    return {
        section.key: anchors[section.start]
        for section in document.sections
        if section.start in anchors
    }


def cited_disputed_lines(
    document: Document,
    start: int,
    end: int,
    disputes: Mapping[str, tuple[str, ...]],
) -> list[str]:
    """Render a line range with its cited notes and dispute notices under headings."""
    notices = _dispute_notices(document, disputes, indent=False)
    page_notices: tuple[str, ...] = ()
    page_line = None
    if (start, end) == (document.body_start, document.top_end):
        titles = list(disputes.get(document.path, ()))
        for fragment in LEGACY_PAGE_TARGETS:
            legacy_titles = disputes.get(f"{document.path}#{fragment}", ())
            if legacy_titles and is_legacy_page_target(document, fragment):
                titles.extend(legacy_titles)
        if titles:
            page_notices = tuple(f"Disputed: {title}" for title in titles)
            page_line = page_notice_line(document)

    def render_line(source_line: int, line: str) -> tuple[str, ...]:
        heading_notices = notices.get(source_line, ())
        if source_line + 1 == page_line:
            return (line, *heading_notices, *page_notices)
        return (line, *heading_notices)

    lines = list(document.cited_lines(None, start=start, end=end, line_renderer=render_line))
    return [*page_notices, *lines] if page_line == start else lines


def annotate_disputes(
    document: Document,
    lines: list[str],
    source_lines: list[int | None],
    disputes: Mapping[str, tuple[str, ...]],
) -> list[str]:
    """Insert conflict notices directly after their target headings."""
    notices = _dispute_notices(document, disputes, indent=True)
    annotated: list[str] = []
    for line, source_line in zip(lines, source_lines, strict=True):
        annotated.append(line)
        if source_line is not None:
            annotated.extend(notices.get(source_line, ()))
    return annotated


def _dispute_notices(
    document: Document, disputes: Mapping[str, tuple[str, ...]], *, indent: bool
) -> dict[int, tuple[str, ...]]:
    """The rendered notices keyed by the source line of each targeted heading."""
    notices = {}
    for line, slug in heading_anchors(document).items():
        titles = disputes.get(f"{document.path}#{slug}", ())
        if not titles:
            continue
        heading = parse_heading(document.lines[line])
        level = 1 if heading is None else heading[0]
        prefix = "  " * (level - 1) if indent else ""
        notices[line] = tuple(f"{prefix}Disputed: {title}" for title in titles)
    return notices


def heading_anchor(document: Document, fragment: str) -> str | None:
    """Return the heading slug named by a slug or numbered section locator."""
    anchors = heading_anchors(document)
    if fragment in anchors.values():
        return fragment
    selection = select(document, fragment)
    if selection is None or selection.section is None:
        return None
    return anchors.get(selection.section.start)


def is_legacy_page_target(document: Document, fragment: str) -> bool:
    """Recognize old page conflict fragments when no heading owns that slug."""
    return fragment in LEGACY_PAGE_TARGETS and fragment not in heading_anchors(document).values()


def page_notice_line(document: Document) -> int:
    """The insertion point after a leading H1 or at the start of the body."""
    for line in range(document.body_start, len(document.lines)):
        if document.lines[line].strip():
            if line in document.h1_positions:
                return line + 1
            break
    return document.body_start


def heading_anchors(document: Document) -> dict[int, str]:
    """Map heading lines at every level to their unique anchors."""

    hidden = (
        document.fenced_lines
        | document.footnotes.definition_lines
        | {
            index
            for comment in document.metadata_comments
            if comment.closed
            for index in range(comment.span.start, comment.span.end)
        }
    )
    occurrences: Counter[str] = Counter()
    anchors: dict[int, str] = {}
    for index in range(document.body_start, len(document.lines)):
        if index in hidden:
            continue
        heading = parse_heading(document.lines[index])
        if heading is None:
            continue
        base = heading_slug(heading[1])
        anchor = base
        while anchor in occurrences:
            occurrences[base] += 1
            anchor = f"{base}-{occurrences[base]}"
        occurrences[anchor] = 0
        if base:
            anchors[index] = anchor
    return anchors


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
        return Selection(
            document.h1 or document.title or "",
            document.top_lines(),
            None,
            document.body_start,
            document.top_end,
        )
    section = document.section(fragment)
    if section is None and document.path.startswith("observations/") and fragment:
        slug = lower_heading(fragment)
        section = next(
            (item for item in document.sections if legacy_heading_slug(item.heading) == slug),
            None,
        )
    if section is None:
        return None
    return Selection(
        section.heading, document.section_lines(section), section, section.start, section.end
    )


def select_heading_slug(document: Document, fragment: str) -> Selection | None:
    """Select the block beginning at a GitHub heading slug, including H1 and H4-H6."""
    anchors = heading_anchors(document)
    start = next((line for line, anchor in anchors.items() if anchor == fragment), None)
    if start is None:
        return None
    parsed = parse_heading(document.lines[start])
    if parsed is None:
        return None
    level, heading = parsed
    section = next((item for item in document.sections if item.start == start), None)
    if section is not None:
        return Selection(
            heading, document.section_lines(section), section, section.start, section.end
        )
    if level == 1:
        return Selection(heading, document.top_lines(), None, document.body_start, document.top_end)

    end = len(document.lines)
    for line in sorted(document.heading_lines):
        if line <= start:
            continue
        following = parse_heading(document.lines[line])
        if following is not None and following[0] <= level:
            end = line
            break
    lines = list(document.lines[start:end])
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return Selection(heading, tuple(lines), None, start, end)


def header(locator: str, heading: str, status: str | None) -> str:
    """The line before a block: locator, heading, and, for curated files, status."""
    parts = [locator, heading]
    if status is not None:
        parts.append(status)
    return " | ".join(parts)


def article_header(document: Document, locator: str, heading: str, section: Section | None) -> str:
    """Show article or source metadata and the oldest as-of date in the selected prose."""
    article = ArticleMeta.read(document, section)
    is_source = document.path.startswith("sources/")
    if is_source:
        label, value = "source, synced", article.synced
    else:
        label, value = "updated", article.updated

    if isinstance(value, date):
        status = f"{label} {value.isoformat()}"
    elif value is None:
        status = "updated unknown" if label == "updated" else "unknown"
    else:
        status = "invalid"
    if is_source:
        for field in ("date", "origin"):
            value_text = document.scalar(field)
            if value_text:
                status += f" | {field} {value_text}"
        status += supersession(document)
    fragment = locator.partition("#")[2]
    h1_slug = (
        heading_anchors(document).get(document.h1_positions[0]) if document.h1_positions else None
    )
    if section is not None or fragment == "top" or (fragment != "title" and fragment == h1_slug):
        oldest = document.oldest_as_of(section)
        if oldest is not None:
            status += f" | as of {oldest.isoformat()}"
    return header(locator, heading, status)


def supersession(document: Document) -> str:
    """The header suffix for a superseded source record."""
    if document.path.startswith("sources/") and (target := document.scalar("superseded_by")):
        return f" | superseded by {target}"
    return ""


def block(head: str, lines: Sequence[str]) -> str:
    """A header and its lines, ending with a newline."""
    return "\n".join([head, *lines]) + "\n"
