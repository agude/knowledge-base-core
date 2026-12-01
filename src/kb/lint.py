"""Article structure, metadata, and local reference checks."""

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Self

from kb import corpus, links, locators, model, snapshot
from kb.meta import ArticleMeta, Invalid
from kb.model import Document

MAX_H2_LINES = 50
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


def references(document: Document) -> list[Reference]:
    """Return Markdown links read from one parsed document."""
    metadata_lines = {
        line_index
        for comment in document.metadata_comments
        for line_index in range(comment.span.start, comment.span.end)
    }
    link_lines = [
        ""
        if (
            line_index < document.body_start
            or line_index in document.fenced_lines
            or line_index in metadata_lines
        )
        else _INLINE_CODE.sub("", line)
        for line_index, line in enumerate(document.lines)
    ]
    return [
        Reference(document.path, line, destination)
        for line, destination in links.destinations(link_lines)
    ]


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
        and (section.heading == fragment or locators.heading_slug(section.heading) == lowered)
        for section in document.sections
    )


def reference_findings(
    root: Path,
    source: Document,
    documents: dict[str, Document],
    *,
    content: snapshot.Content | None = None,
) -> list[Finding]:
    """Check one document's local links, caching each Markdown target."""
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

        target_document = documents.get(relpath)
        if target_document is None:
            target_document = model.parse(relpath, corpus.decode_text(content.read_bytes(relpath)))
            documents[relpath] = target_document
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
    return findings


def check_document(document: Document) -> list[Finding]:
    """Return structural and metadata findings for one parsed article."""
    findings: list[Finding] = []
    _check_front_matter(document, findings)
    _check_headings(document, findings)
    _check_section_metadata(document, findings)
    return sorted(findings, key=_finding_order)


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

    seen_headings: set[str] = set()
    for section in document.sections:
        if section.level != 2:
            continue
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
    for comment in document.metadata_comments:
        findings.append(Finding.deprecated(document.path, comment.span.start + 1, "section marker"))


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
