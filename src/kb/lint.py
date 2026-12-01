"""Article structure, metadata, and local reference checks."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Self

from kb import corpus, dates, locators, model, names, snapshot
from kb.link_index import LinkIndex
from kb.links import references as references
from kb.meta import ArticleMeta, Invalid
from kb.model import Document

EXTRACT_PLACEHOLDER = "**TODO: Summarize the extracted section.**"
MAX_H2_LINES = 50
MAX_ARTICLE_LINES = 300
MAX_ARTICLE_H2S = 15
DEFAULT_STALE_LIMIT = 20
TEMPLATE_PLACEHOLDER = "**TODO: Replace this paragraph with the page lead.**"
RETIRED_PAGE_FIELDS = frozenset({"ttl", "verified", "sources", "conflict"})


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


@dataclass(frozen=True, order=True)
class StaleDate:
    """A dated fact and the most specific Status or Open items section that contains it."""

    date: date
    locator: str
    heading: str


def orphan_findings(index: LinkIndex) -> list[Finding]:
    """Report V3 orphans outside the knowledge and top-level area indexes."""
    return [
        Finding(
            path, 1, "warning", "V3: orphan page has no inbound links from other knowledge pages"
        )
        for path in index.orphans()
        if not (path.endswith("/index.md") and path.count("/") <= 2)
    ]


def name_findings(page_names: Iterable[names.PageName]) -> list[Finding]:
    """Report V4 collisions on each page that declares a shared name."""
    by_name: defaultdict[str, list[names.PageName]] = defaultdict(list)
    for name in page_names:
        by_name[name.key].append(name)
    findings: list[Finding] = []
    for matches in by_name.values():
        if len(matches) < 2:
            continue
        for name in matches:
            others = ", ".join(other.path for other in matches if other.path != name.path)
            message = f"V4: title or alias {name.text!r} also used by {others}"
            findings.append(Finding(name.path, name.line, "error", message))
    return findings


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


def fragment_resolves(document: Document, fragment: str) -> bool:
    """Whether a fragment selects text or names a heading in the document."""
    if fragment in {"title", "top"} and locators.select(document, fragment) is not None:
        return True
    if locators.NUMBERED.fullmatch(fragment):
        normalized = ".".join(part.lstrip("0") or "0" for part in fragment.split("."))
        if locators.select(document, normalized) is not None:
            return True
    # Preserve exact text and legacy ASCII slugs for H2 and H3 locators.
    # Markdown anchors also cover headings at other levels.
    lowered = locators.lower_heading(fragment)
    return (
        any(
            section.level in (2, 3)
            and (
                section.heading == fragment
                or locators.legacy_heading_slug(section.heading) == lowered
            )
            for section in document.sections
        )
        or fragment in locators.heading_anchors(document).values()
    )


def reference_findings(
    root: Path,
    source: Document,
    documents: dict[str, Document],
    *,
    content: snapshot.Content | None = None,
) -> list[Finding]:
    """Check local links and cited observations, caching each Markdown target."""
    findings: list[Finding] = []
    allow_dangling_links = source.path.startswith(("sources/", "questions/resolved/"))
    content = snapshot.Worktree(root) if content is None else content
    for reference in references(source):
        target = reference.local_target(decode_percent_escapes=True)
        if target is None:
            continue
        fragment = target.fragment
        try:
            relpath = content.resolve(target.path)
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
            if allow_dangling_links:
                continue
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
        if not fragment or not relpath.endswith(".md"):
            continue

        target_document = _target_document(content, documents, relpath)
        if relpath.startswith("knowledge/") and locators.NUMBERED.fullmatch(fragment):
            if fragment not in locators.heading_anchors(target_document).values():
                findings.append(
                    Finding(
                        reference.source_path,
                        reference.line,
                        "error",
                        f"use a heading slug instead of a numeric link fragment: {reference.destination}",
                    )
                )
        elif not allow_dangling_links and not fragment_resolves(target_document, fragment):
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
    findings.extend(_observation_findings(content, source, documents))
    return findings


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
    placeholders = {
        TEMPLATE_PLACEHOLDER: "unfinished page template placeholder",
        EXTRACT_PLACEHOLDER: "unfinished extracted section summary",
    }
    for index in range(document.body_start, len(document.lines)):
        message = placeholders.get(document.lines[index].strip())
        if message is not None and index not in document.fenced_lines:
            _add(findings, document, index + 1, "warning", message)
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
        if field.name in RETIRED_PAGE_FIELDS:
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
