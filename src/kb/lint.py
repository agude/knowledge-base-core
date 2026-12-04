"""Article structure, metadata, and local reference checks."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Self

from kb import corpus, dates, links, locators, model, snapshot
from kb.meta import ArticleMeta, Invalid
from kb.model import Document

ARTICLES_ROOT = "knowledge"
_ASSET_SUFFIXES = frozenset({".gif", ".jpeg", ".jpg", ".pdf", ".png", ".svg", ".webp"})
MAX_H2_LINES = 50
MAX_ARTICLE_LINES = 300
MAX_ARTICLE_H2S = 15
DEFAULT_STALE_LIMIT = 20
_EXTERNAL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_INLINE_CODE = re.compile(r"`+[^`]*`+")


@dataclass(frozen=True)
class Finding:
    """One lint error or warning at a one-based source line.

    target is the content-relative file that a reference finding names, when it resolves
    inside the repository. Publication uses it to tell whether a change removed that file.
    reference identifies its kind and original destination across snapshots, regardless
    of line number or the particular validation error.
    """

    path: str
    line: int
    severity: str
    message: str
    target: str | None = None
    reference: tuple[str, str] | None = None
    is_deprecation: bool = False

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.severity}: {self.message}"

    @classmethod
    def deprecated(cls, path: str, line: int, message: str) -> Self:
        """Report deprecated syntax as a warning with a stable prefix."""
        return cls(path, line, "warning", f"deprecated: {message}", is_deprecation=True)


@dataclass(frozen=True)
class Reference:
    """One local Markdown link at a one-based source line."""

    source_path: str
    line: int
    destination: str


@dataclass(frozen=True, order=True)
class StaleDate:
    """A dated fact and the most specific Status or Open items section that contains it."""

    date: date
    locator: str
    heading: str


def stale_dates(documents: Iterable[Document], limit: int = DEFAULT_STALE_LIMIT) -> list[StaleDate]:
    """Return up to limit dates, oldest first, from Status and Open items sections."""
    found: list[StaleDate] = []
    for document in documents:
        sections = [
            section
            for section in reversed(document.sections)
            if section.heading.casefold() in {"status", "open items"}
        ]
        if not sections:
            continue
        for mention in document.as_of_mentions:
            if mention.date is None:
                continue
            for section in sections:
                if section.start < mention.line < section.end:
                    found.append(
                        StaleDate(mention.date, f"{document.path}#{section.key}", section.heading)
                    )
                    break
    return sorted(found)[:limit]


@dataclass(frozen=True)
class WikiLink:
    """One Quartz wikilink at a one-based source line; fragment is None without '#'."""

    source_path: str
    line: int
    target: str
    fragment: str | None

    @property
    def text(self) -> str:
        return f"[[{self.target}{'' if self.fragment is None else '#' + self.fragment}]]"


def references(document: Document) -> list[Reference]:
    """Return Markdown links read from one parsed document."""
    return [
        Reference(document.path, line, destination)
        for line, destination in links.destinations(_link_lines(document))
    ]


def wikilinks(document: Document) -> list[WikiLink]:
    """Return Quartz wikilinks read from one parsed document."""
    return [
        WikiLink(document.path, line, target, fragment)
        for line, target, fragment in links.wikilinks(_link_lines(document))
    ]


def resolve_wikilink(source_path: str, target: str, pages: Iterable[str]) -> list[str]:
    """Pages a wikilink target names under Quartz's "shortest" link resolution.

    An empty target names the source page. A target equal to exactly one page's file name
    names that page; otherwise the target is a path under knowledge/. Spaces read as
    hyphens and a trailing .md is ignored, as in Quartz slugs. More than one result means
    the target is ambiguous.
    """
    if not target:
        return [source_path]
    name = target.removesuffix(".md").replace(" ", "-")
    pages = list(pages)
    matches = (
        [page for page in pages if PurePosixPath(page).stem == name] if "/" not in name else []
    )
    if len(matches) == 1:
        return matches
    path = f"{ARTICLES_ROOT}/{name}.md"
    if path in pages:
        return [path]
    return matches


def _link_lines(document: Document) -> list[str]:
    """Document lines with front matter, fences, metadata, and inline code blanked."""
    link_lines = [
        ""
        if (
            line_index < document.body_start
            or line_index in document.fenced_lines
            or line_index in document.footnotes.definition_code_lines
        )
        else line
        for line_index, line in enumerate(document.lines)
    ]
    for comment in document.metadata_comments:
        if comment.closed:
            last = comment.span.end - 1
            link_lines[comment.span.start : last] = [""] * (last - comment.span.start)
            link_lines[last] = link_lines[last].partition("-->")[2]
    return [_INLINE_CODE.sub("", line) for line in link_lines]


def fragment_resolves(document: Document, fragment: str) -> bool:
    """Whether a fragment selects text or names an H2/H3 heading in the document."""
    if fragment in {"title", "top"} and locators.select(document, fragment) is not None:
        return True
    if locators.NUMBERED.fullmatch(fragment):
        normalized = ".".join(part.lstrip("0") or "0" for part in fragment.split("."))
        if locators.select(document, normalized) is not None:
            return True
    # A heading matches by its exact text or by its ASCII GitHub-style slug, the form
    # that Markdown heading anchors take.
    lowered = locators.lower_heading(fragment)
    return any(
        section.level in (2, 3)
        and (
            section.heading == fragment or locators.legacy_heading_slug(section.heading) == lowered
        )
        for section in document.sections
    )


def reference_findings(
    root: Path,
    source: Document,
    documents: dict[str, Document],
    *,
    content: snapshot.Content | None = None,
    pages: Iterable[str] | None = None,
) -> list[Finding]:
    """Check local links, wikilinks, and cited observations, caching each Markdown target.

    pages lists the articles that wikilinks resolve against; it is read from content
    when a wikilink needs it and the caller did not pass it.
    """
    findings: list[Finding] = []
    content = snapshot.Worktree(root) if content is None else content
    for reference in references(source):
        path, has_fragment, fragment = reference.destination.partition("#")
        if _external_or_absolute(reference.destination, path):
            continue

        try:
            source_file = PurePosixPath(source.path)
            target = str(source_file.parent / path) if path else str(source_file)
            relpath = content.resolve(target)
        except ValueError:
            message = f"local Markdown link escapes content root: {reference.destination}"
            findings.append(
                Finding(
                    reference.source_path,
                    reference.line,
                    "error",
                    message,
                    reference=("link", reference.destination),
                )
            )
            continue

        if not content.is_file(relpath):
            message = f"missing local Markdown link target: {reference.destination}"
            findings.append(
                Finding(
                    reference.source_path,
                    reference.line,
                    "error",
                    message,
                    relpath,
                    ("link", reference.destination),
                )
            )
            continue
        if not has_fragment or not fragment or not relpath.endswith(".md"):
            continue

        target_document = _target_document(content, documents, relpath)
        if not fragment_resolves(target_document, fragment):
            message = f"missing local Markdown link anchor '#{fragment}': {reference.destination}"
            findings.append(
                Finding(
                    reference.source_path,
                    reference.line,
                    "error",
                    message,
                    relpath,
                    ("link", reference.destination),
                )
            )
    found_wikilinks = wikilinks(source)
    if found_wikilinks:
        page_list = content.markdown_files() if pages is None else list(pages)
        for link in found_wikilinks:
            findings.extend(_wikilink_findings(content, documents, link, page_list))
    findings.extend(_observation_findings(content, source, documents))
    return findings


def _wikilink_findings(
    content: snapshot.Content, documents: dict[str, Document], link: WikiLink, pages: list[str]
) -> list[Finding]:
    """At most one error for a wikilink that names no page, several pages, or no heading."""
    if PurePosixPath(link.target).suffix.lower() in _ASSET_SUFFIXES:
        return []
    resolved = resolve_wikilink(link.source_path, link.target, pages)
    reference = ("wikilink", link.text)
    if not resolved:
        message = f"missing wikilink target: {link.text}"
        return [Finding(link.source_path, link.line, "error", message, reference=reference)]
    if len(resolved) > 1:
        message = f"ambiguous wikilink target: {link.text} matches {', '.join(resolved)}"
        return [Finding(link.source_path, link.line, "error", message, reference=reference)]
    relpath = resolved[0]
    if not link.fragment or link.fragment.startswith("^"):
        return []
    target_document = _target_document(content, documents, relpath)
    if locators.heading_slug(link.fragment) in locators.heading_slugs(target_document):
        return []
    message = f"missing wikilink heading '#{link.fragment}': {link.text}"
    return [Finding(link.source_path, link.line, "error", message, relpath, reference)]


def _target_document(
    content: snapshot.Content, documents: dict[str, Document], relpath: str
) -> Document:
    if relpath not in documents:
        documents[relpath] = model.parse(relpath, corpus.decode_text(content.read_bytes(relpath)))
    return documents[relpath]


def _observation_findings(
    content: snapshot.Content, source: Document, documents: dict[str, Document]
) -> list[Finding]:
    findings: list[Finding] = []
    for definition in source.footnotes.definitions:
        for observation in definition.observations:
            locator = locators.parse_locator(observation.locator)
            relpath = None
            if locator.path.startswith("observations/pending/"):
                archived = observation.locator.replace(
                    "observations/pending/", "observations/archived/", 1
                )
                message = f"pending footnote observation: {observation.locator}; use {archived}"
            else:
                message = f"unresolved footnote observation: {observation.locator}"
                relpath = _observation_target(content, locator.path)
            if relpath is not None and content.is_file(relpath):
                if locator.fragment is None:
                    continue
                target = _target_document(content, documents, relpath)
                if locators.select(target, locator.fragment) is not None:
                    continue
            findings.append(
                Finding(
                    source.path,
                    observation.line + 1,
                    "error",
                    message,
                    relpath,
                    ("observation", observation.locator),
                )
            )
    return findings


def _observation_target(content: snapshot.Content, path: str) -> str | None:
    archived = "observations/archived/"
    resolved = _resolve_observation(content, path)
    if (
        resolved is not None
        and path.startswith(archived)
        and resolved.startswith(archived)
        and not content.is_file(resolved)
    ):
        pending = "observations/pending/" + path.removeprefix(archived)
        fallback = _resolve_observation(content, pending)
        if fallback is not None and content.is_file(fallback):
            return fallback
    return resolved


def _resolve_observation(content: snapshot.Content, path: str) -> str | None:
    try:
        resolved = content.resolve(path)
    except (ValueError, RuntimeError):
        return None
    return resolved if resolved.startswith("observations/") else None


def check_document(document: Document) -> list[Finding]:
    """Return structural and metadata findings for one parsed article."""
    findings: list[Finding] = []
    _check_front_matter(document, findings)
    _check_headings(document, findings)
    _check_section_metadata(document, findings)
    _check_footnotes(document, findings)
    for mention in document.as_of_mentions:
        if mention.date is None:
            message = f"malformed as of date, expected YYYY-MM-DD: {mention.text}"
            _add(findings, document, mention.line + 1, "warning", message)
    return sorted(findings, key=_finding_order)


def _check_footnotes(document: Document, findings: list[Finding]) -> None:
    notes = document.footnotes
    used = notes.used_labels(document.body_start, len(document.lines))
    defined: set[str] = set()
    references = list(notes.references)
    for definition in notes.definitions:
        label = definition.label
        if label in defined:
            _add(
                findings, document, definition.start + 1, "error", f"duplicate footnote [^{label}]"
            )
        elif label not in used:
            _add(findings, document, definition.start + 1, "error", f"unused footnote [^{label}]")
        defined.add(label)
        references.extend(definition.references)
    for nested in notes.nested_definitions:
        _add(
            findings,
            document,
            nested.line + 1,
            "error",
            f"footnote definition inside {nested.container}",
        )
        defined.add(nested.label)
    for reference in references:
        if reference.label not in defined:
            _add(
                findings,
                document,
                reference.line + 1,
                "error",
                f"undefined footnote [^{reference.label}]",
            )


def _check_front_matter(document: Document, findings: list[Finding]) -> None:
    article = ArticleMeta.read(document)
    fields = {"title": article.title, "updated": article.updated}
    for name, value in fields.items():
        line = model.front_field_line(document, name) or 1
        if value is None or (isinstance(value, Invalid) and not value.text):
            _add(findings, document, line, "error", f"front matter missing {name}")
        elif isinstance(value, Invalid):
            _add(findings, document, line, "error", f"{name} is not a YYYY-MM-DD date")
    for field in document.front_fields:
        if field.name in {"ttl", "verified", "sources"}:
            findings.append(
                Finding.deprecated(
                    document.path, field.span.start + 1, f"front matter {field.name}"
                )
            )


def _check_headings(document: Document, findings: list[Finding]) -> None:
    if not document.h1_positions:
        _add(findings, document, 1, "error", "no H1")
    else:
        for line_index in document.h1_positions[1:]:
            _add(
                findings,
                document,
                line_index + 1,
                "error",
                "second H1 (one article, one H1)",
            )

    if document.unclosed_fence_start is not None:
        _add(
            findings,
            document,
            document.unclosed_fence_start + 1,
            "error",
            "unclosed code fence",
        )

    h2s = [section for section in document.sections if section.level == 2]
    for count, maximum, unit in (
        (len(document.lines), MAX_ARTICLE_LINES, "lines"),
        (len(h2s), MAX_ARTICLE_H2S, "H2 sections"),
    ):
        if count > maximum:
            _add(findings, document, 1, "warning", f"article has {count} {unit} (max {maximum})")

    seen_headings: set[str] = set()
    for section in h2s:
        if dates.heading_has_date(section.heading):
            _add(findings, document, section.start + 1, "warning", "H2 heading contains a date")
        if section.heading == "Related" and section != h2s[-1]:
            _add(findings, document, section.start + 1, "warning", "Related must be the last H2")
        line_count = section.end - section.start
        if line_count > MAX_H2_LINES:
            _add(
                findings,
                document,
                section.start + 1,
                "warning",
                f"H2 is {line_count} lines (max {MAX_H2_LINES}): {section.heading}",
            )
        if section.heading in seen_headings:
            _add(
                findings,
                document,
                section.start + 1,
                "warning",
                f"duplicate H2 text: {section.heading}",
            )
        seen_headings.add(section.heading)


def _check_section_metadata(document: Document, findings: list[Finding]) -> None:
    for diagnostic in document.metadata_diagnostics:
        _add(findings, document, diagnostic.line_index + 1, "error", diagnostic.message)
    for comment in document.metadata_comments:
        if not comment.diagnostics:
            findings.append(
                Finding.deprecated(document.path, comment.span.start + 1, "section marker")
            )


def _external_or_absolute(destination: str, path: str) -> bool:
    """Whether a target is a URL or an absolute path, both outside local linting."""
    return (
        destination.startswith("//")
        or _EXTERNAL_SCHEME.match(destination) is not None
        or path.startswith("/")
        or PureWindowsPath(path).is_absolute()
    )


def _add(
    findings: list[Finding], document: Document, line: int, severity: str, message: str
) -> None:
    findings.append(Finding(document.path, line, severity, message))


def _finding_order(finding: Finding) -> tuple[str, int, int, str]:
    """Stable path and line order, with errors before warnings on the same line."""
    return (
        finding.path,
        finding.line,
        0 if finding.severity == "error" else 1,
        finding.message,
    )
