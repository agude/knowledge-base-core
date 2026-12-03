"""Article structure, metadata, and local reference checks."""

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Self

from kb import (
    areas,
    corpus,
    dates,
    footnotes,
    locators,
    markdown,
    model,
    names,
    proposal,
    question,
    snapshot,
)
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
RETIRED_PAGE_FIELDS = frozenset(
    {"ttl", "verified", "sources", "conflict", "kind", "private", "recheck"}
)
_SENTENCE_END = re.compile(
    rf"""(?ix)
    (?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\betc)(?<!\bcf)(?<!\bfig)(?<!\bno)(?<!\bu\.s)
    (?<!(?-i:\b[A-Z]))(?<!\.)
    [.!?](?:[\"')\]]*)(?:\s*{footnotes.LABEL.pattern})*(?=\s|$)
    """
)


@dataclass(frozen=True)
class Finding:
    """One lint error or warning at a one-based source line.

    target is the content-relative file that a reference finding names, when it resolves
    inside the repository. Publication uses it to tell whether a change removed that file.
    reference identifies its kind and original destination across snapshots, regardless
    of line number or the particular validation error.
    kind groups warnings whose detailed messages vary.
    """

    path: str
    line: int
    severity: str
    message: str
    target: str | None = None
    reference: tuple[str, str] | None = None
    is_deprecation: bool = False
    kind: str | None = None

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.severity}: {self.message}"

    @classmethod
    def deprecated(cls, path: str, line: int, message: str) -> Self:
        """Report deprecated syntax as a warning with a stable prefix."""
        return cls(path, line, "warning", f"deprecated: {message}", is_deprecation=True)


def symlink_findings(paths: Iterable[str]) -> list[Finding]:
    """Report one error per symlink in the published areas."""
    return [
        Finding(path, 1, "error", "symlinks are not allowed in content") for path in sorted(paths)
    ]


@dataclass(frozen=True, order=True)
class StaleDate:
    """A dated fact and the most specific Status or Open items section that contains it."""

    date: date
    locator: str
    heading: str


@dataclass(frozen=True)
class StalePage:
    """A knowledge page grouped with every dated fact in its Status and Open items."""

    path: str
    dates: tuple[StaleDate, ...]


@dataclass(frozen=True)
class QuestionReference:
    """A resolved question locator or the reason it could not be resolved."""

    document: Document | None
    path: str | None
    problem: str | None


def question_findings(
    root: Path,
    *,
    content: snapshot.Content | None = None,
    documents: dict[str, Document] | None = None,
    paths: Iterable[str] | None = None,
    related_to: frozenset[str] | None = None,
) -> list[Finding]:
    """Validate selected open questions and their context, target, and claim locators."""
    content = snapshot.Worktree(root) if content is None else content
    question_paths = (
        content.markdown_files("questions/open") if paths is None else sorted(set(paths))
    )
    context_resolver = areas.PathResolver(content)
    cached_documents = {} if documents is None else dict(documents)
    findings: list[Finding] = []
    for path in question_paths:
        document = _question_document(path, content, cached_documents, findings)
        if document is None:
            continue
        if related_to is not None and not _question_matches_scope(
            document, context_resolver, content, related_to
        ):
            continue
        selected = _question_document_findings(
            document, content, cached_documents, context_resolver
        )
        findings.extend(
            selected
            if question.kind(document) == "proposal"
            else [replace(finding, message=f"V6: {finding.message}") for finding in selected]
        )
    return findings


def _question_matches_scope(
    document: Document,
    context_resolver: areas.PathResolver,
    content: snapshot.Content,
    scopes: frozenset[str],
) -> bool:
    """Whether a question's context or target is inside any selected lint path."""
    context = context_resolver.canonical_area(document.scalar("context"))
    if context is not None and _path_under(context, scopes):
        return True
    target = document.scalar("target")
    if target is None:
        return False
    try:
        path = content.resolve(locators.parse_locator(target).path)
    except (ValueError, RuntimeError):
        return False
    return _path_under(path, scopes)


def _path_under(path: str, scopes: frozenset[str]) -> bool:
    """Whether a content path is equal to or below a selected path."""
    return any(path == scope or path.startswith(scope.rstrip("/") + "/") for scope in scopes)


def question_document_findings(
    document: Document,
    *,
    content: snapshot.Content,
    resolver: areas.PathResolver | None = None,
    proposal_target_is_valid: bool = False,
) -> list[Finding]:
    """Validate one question with the same V6 rules used for snapshots."""
    cached_documents = {document.path: document}
    path_resolver = areas.PathResolver(content) if resolver is None else resolver
    findings = _question_document_findings(
        document,
        content,
        cached_documents,
        path_resolver,
        proposal_target_is_valid=proposal_target_is_valid,
    )
    if question.kind(document) == "proposal":
        return findings
    return [replace(finding, message=f"V6: {finding.message}") for finding in findings]


def _question_document_findings(
    document: Document,
    content: snapshot.Content,
    documents: dict[str, Document],
    context_resolver: areas.PathResolver,
    *,
    proposal_target_is_valid: bool = False,
) -> list[Finding]:
    """Check the shared metadata, context, target, and claims of one question."""
    findings = _question_field_findings(document)
    fields = {field.name for field in document.front_fields}
    kind_value = document.scalar("kind")
    kind = "gap" if "kind" not in fields else (kind_value or "(missing)")
    if kind not in {"gap", "conflict", "proposal"}:
        line = model.front_field_line(document, "kind") or 1
        findings.append(Finding(document.path, line, "error", f"unknown question kind: {kind}"))
        return findings
    if kind == "proposal":
        if not proposal_target_is_valid:
            findings.extend(_proposal_target_findings(document, content.root))
        return findings
    findings.extend(_question_context_findings(document, context_resolver))
    if kind == "gap":
        findings.extend(_gap_question_findings(document))
        return findings
    findings.extend(_conflict_target_findings(document, content, documents))
    findings.extend(_conflict_claim_findings(document, content, documents))
    return findings


def _proposal_target_findings(document: Document, content_root: Path) -> list[Finding]:
    """Require proposal questions to name a safe destination outside the KB content."""
    value = document.scalar("target")
    line = (
        model.front_field_line(document, "target") or model.front_field_line(document, "kind") or 1
    )
    try:
        proposal.validate_target(value, content_root)
    except proposal.InvalidTarget as error:
        message = (
            "proposal question is missing target"
            if value is None
            else f"invalid proposal target: {error}"
        )
        return [Finding(document.path, line, "error", message)]
    return []


def _question_document(
    path: str,
    content: snapshot.Content,
    documents: dict[str, Document],
    findings: list[Finding],
) -> Document | None:
    """Read one question and report decoding or snapshot errors."""
    if path in documents:
        return documents[path]
    try:
        raw = content.read_bytes(path)
        raw.decode("utf-8")
    except UnicodeDecodeError:
        findings.append(Finding(path, 1, "error", "question is not valid UTF-8"))
        return None
    except (OSError, ValueError) as error:
        findings.append(Finding(path, 1, "error", f"cannot read question: {error}"))
        return None
    documents[path] = model.parse_front_matter(path, corpus.decode_text(raw))
    return documents[path]


def _question_field_findings(document: Document) -> list[Finding]:
    """Report duplicate fields shared by gaps and conflicts."""
    findings: list[Finding] = []
    fields = {field.name: field for field in document.front_fields}
    for name in ("context", "kind", "target", "claims"):
        if sum(field.name == name for field in document.front_fields) > 1:
            findings.append(
                Finding(
                    document.path,
                    fields[name].span.start + 1,
                    "error",
                    f"duplicate question field {name}",
                )
            )
    return findings


def _question_context_findings(
    document: Document,
    context_resolver: areas.PathResolver,
) -> list[Finding]:
    """Require a question context to resolve in the selected content snapshot."""
    context = document.scalar("context")
    if context_resolver.context_resolves(context):
        return []
    suggestion = context_resolver.nearest_area(context)
    message = f"question context does not resolve: {context or '(missing)'}"
    if suggestion is not None:
        message += f"; use {suggestion}"
    return [
        Finding(
            document.path,
            model.front_field_line(document, "context") or 1,
            "error",
            message,
            context_resolver.canonical_area(context),
            None if context is None else ("question-context", context),
        )
    ]


def _gap_question_findings(document: Document) -> list[Finding]:
    """Require gap questions to omit conflict-only fields."""
    fields = {field.name for field in document.front_fields}
    if "target" not in fields and "claims" not in fields:
        return []
    line = (
        model.front_field_line(document, "target")
        or model.front_field_line(document, "claims")
        or 1
    )
    return [Finding(document.path, line, "error", "gap questions cannot have target or claims")]


def _conflict_target_findings(
    document: Document, content: snapshot.Content, documents: dict[str, Document]
) -> list[Finding]:
    """Validate a conflict target against its knowledge article in the snapshot."""
    value = document.scalar("target")
    line = model.front_field_line(document, "target") or 1
    if value is None:
        return [
            Finding(
                document.path,
                model.front_field_line(document, "kind") or 1,
                "error",
                "conflict question is missing target",
            )
        ]
    result = _question_target_document(value, content, documents)
    if result.problem is not None:
        return [
            Finding(
                document.path,
                line,
                "error",
                f"conflict target {result.problem}: {value}",
                result.path,
                ("question-target", value),
            )
        ]
    assert result.document is not None
    locator = locators.parse_locator(value)
    if locator.fragment is None or locators.is_legacy_page_target(
        result.document, locator.fragment
    ):
        return []
    if locators.heading_anchor(result.document, locator.fragment) == locator.fragment:
        return []
    return [
        Finding(
            document.path,
            line,
            "error",
            f"conflict target has no heading slug #{locator.fragment}: {value}",
            result.path,
            ("question-target", value),
        )
    ]


def _conflict_claim_findings(
    document: Document, content: snapshot.Content, documents: dict[str, Document]
) -> list[Finding]:
    """Validate conflict claims and their source locators."""
    findings: list[Finding] = []
    claims_field = next((field for field in document.front_fields if field.name == "claims"), None)
    try:
        claims = question.read_claims(document)
    except question.InvalidClaims as error:
        findings.append(
            Finding(
                document.path,
                model.front_field_line(document, "claims") or 1,
                "error",
                f"invalid claims: {error}",
            )
        )
        return findings
    if len(claims) < 2:
        findings.append(
            Finding(
                document.path,
                model.front_field_line(document, "claims") or 1,
                "error",
                "conflict question needs at least two claims",
            )
        )
    claim_lines = (
        [] if claims_field is None else [index + 1 for index in claims_field.item_line_indices]
    )
    for index, claim in enumerate(claims):
        line = (
            claim_lines[index]
            if index < len(claim_lines)
            else (model.front_field_line(document, "claims") or 1)
        )
        result = _question_claim_document(claim.source, content, documents)
        if result.problem is not None:
            findings.append(
                Finding(
                    document.path,
                    line,
                    "error",
                    f"conflict claim source {result.problem}: {claim.source}",
                    result.path,
                    ("question-claim-source", claim.source),
                )
            )
            continue
        if result.document is not None:
            locator = locators.parse_locator(claim.source)
            if (
                locator.fragment is not None
                and locators.select(result.document, locator.fragment) is None
            ):
                findings.append(
                    Finding(
                        document.path,
                        line,
                        "error",
                        f"conflict claim source has no locator: {claim.source}",
                        result.path,
                        ("question-claim-source", claim.source),
                    )
                )
    if _has_duplicate_claim(claims):
        findings.append(
            Finding(
                document.path,
                model.front_field_line(document, "claims") or 1,
                "error",
                "conflict question has identical duplicate claims",
            )
        )
    return findings


def _has_duplicate_claim(claims: Sequence[question.Claim]) -> bool:
    """Find an exact repeated claim, including both its text and source."""
    seen: set[question.Claim] = set()
    for claim in claims:
        if claim in seen:
            return True
        seen.add(claim)
    return False


def _question_target_document(
    value: str, content: snapshot.Content, documents: dict[str, Document]
) -> QuestionReference:
    """Read an existing knowledge article named by a conflict target."""
    locator = locators.parse_locator(value)
    path = locator.path
    if not path.startswith("knowledge/") or not path.endswith(".md"):
        return QuestionReference(
            None, path or None, "must name a Markdown article under knowledge/"
        )
    try:
        resolved = content.resolve(path)
    except (ValueError, RuntimeError):
        return QuestionReference(None, path, "path does not resolve")
    if not resolved.startswith("knowledge/") or not content.is_file(resolved):
        return QuestionReference(None, resolved, "missing target page")
    document = _content_document(resolved, content, documents)
    return QuestionReference(document, resolved, None)


def _question_claim_document(
    value: str,
    content: snapshot.Content,
    documents: dict[str, Document],
) -> QuestionReference:
    """Read a source record or archived observation named by a conflict claim."""
    if footnotes.is_personal_date(value):
        return QuestionReference(None, None, None)
    locator = locators.parse_locator(value)
    path = locator.path
    if path.startswith("observations/archived/") and path.endswith(".md"):
        resolved = footnotes.resolve_observation_path(content, path)
        if resolved is None or not content.is_file(resolved):
            return QuestionReference(None, path, "does not resolve")
    elif path.startswith("sources/") and path.endswith(".md"):
        try:
            resolved = content.resolve(path)
        except (ValueError, RuntimeError):
            return QuestionReference(None, path, "path does not resolve")
        if not resolved.startswith("sources/"):
            return QuestionReference(None, resolved, "resolves outside sources/")
    else:
        return QuestionReference(
            None, path or None, "must name a source record or archived observation"
        )
    if not content.is_file(resolved):
        return QuestionReference(None, resolved, "does not resolve")
    return QuestionReference(_content_document(resolved, content, documents), resolved, None)


def _content_document(
    path: str, content: snapshot.Content, documents: dict[str, Document]
) -> Document:
    """Read and cache a Markdown document from the selected content snapshot."""
    if path not in documents:
        documents[path] = model.parse(path, corpus.decode_text(content.read_bytes(path)))
    return documents[path]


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


def stale_dates(
    documents: Iterable[Document], limit: int | None = DEFAULT_STALE_LIMIT
) -> list[StaleDate]:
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
    ordered = sorted(found)
    return ordered if limit is None else ordered[:limit]


def stale_pages(documents: Iterable[Document], limit: int) -> list[StalePage]:
    """Return pages ordered by their oldest dated fact, with all their dates grouped."""
    dates_by_page: dict[str, list[StaleDate]] = {}
    page_order: list[str] = []
    for entry in stale_dates(documents, limit=None):
        path = entry.locator.partition("#")[0]
        if path not in dates_by_page:
            dates_by_page[path] = []
            page_order.append(path)
        dates_by_page[path].append(entry)
    return [StalePage(path, tuple(dates_by_page[path])) for path in page_order[:limit]]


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
    targets: frozenset[str] | None = None,
) -> list[Finding]:
    """Check local links and cited observations, optionally limited to target paths."""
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
            if targets is not None:
                continue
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

        if targets is not None and relpath not in targets:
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
    findings.extend(_observation_findings(content, source, documents, targets))
    return findings


def _target_document(
    content: snapshot.Content, documents: dict[str, Document], relpath: str
) -> Document:
    if relpath not in documents:
        documents[relpath] = model.parse(relpath, corpus.decode_text(content.read_bytes(relpath)))
    return documents[relpath]


def _observation_findings(
    content: snapshot.Content,
    source: Document,
    documents: dict[str, Document],
    targets: frozenset[str] | None,
) -> list[Finding]:
    findings: list[Finding] = []
    for definition in source.footnotes.definitions:
        for observation in definition.observations:
            locator = locators.parse_locator(observation.locator)
            relpath = None
            archived = locators.archived_observation_locator(observation.locator)
            if archived is not None:
                message = f"pending footnote observation: {observation.locator}; use {archived}"
            else:
                message = f"unresolved footnote observation: {observation.locator}"
                relpath = footnotes.resolve_observation_path(content, locator.path)
            if targets is not None and relpath not in targets:
                continue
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


def check_document(document: Document, *, strict: bool = False) -> list[Finding]:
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
    code_lines = markdown.code_block_lines(document.lines[document.body_start :])
    for index in range(document.body_start, len(document.lines)):
        message = placeholders.get(document.lines[index].strip())
        if message is not None and index - document.body_start not in code_lines:
            _add(findings, document, index + 1, "error", message)
    for mention in document.as_of_mentions:
        if mention.date is None:
            kind = "malformed as of date, expected YYYY-MM-DD"
            _add(
                findings,
                document,
                mention.line + 1,
                "warning",
                f"{kind}: {mention.text}",
                kind=kind,
            )
    if strict or not _has_deprecated_content(document):
        _check_v8(document, findings)
    return sorted(findings, key=_finding_order)


def _has_deprecated_content(document: Document) -> bool:
    """Whether this page still uses syntax that exempts it from V8 during migration."""
    return any(field.name in RETIRED_PAGE_FIELDS for field in document.front_fields) or bool(
        document.metadata_comments or document.metadata_diagnostics
    )


def _check_v8(document: Document, findings: list[Finding]) -> None:
    """Require citations for dated Decisions and History entries and as-of facts."""
    sections = [
        section
        for section in document.sections
        if section.level == 2 and section.heading.casefold() in {"decisions", "history"}
    ]
    if sections:
        _check_dated_list_items(document, sections, findings)
    _check_as_of_citations(document, findings)


def _check_dated_list_items(
    document: Document, sections: list[model.Section], findings: list[Finding]
) -> None:
    """Check top-level Markdown list items inside Decisions or History sections."""
    ranges = [(section.start, section.end, section.heading) for section in sections]
    references = document.footnotes.references
    definition_lines = document.footnotes.definition_lines
    tokens = markdown.block_tokens(document.lines[document.body_start :])
    for index, token in enumerate(tokens):
        if token.type != "list_item_open" or token.level != 1 or token.map is None:
            continue
        start = document.body_start + token.map[0]
        end = document.body_start + token.map[1]
        if any(line in definition_lines for line in range(start, end)):
            continue
        heading = next(
            (
                name
                for section_start, section_end, name in ranges
                if section_start < start < section_end
            ),
            None,
        )
        if heading is None:
            continue

        content = _first_list_paragraph(tokens, index, token.map[0])
        if dates.leading_date(content) is None:
            _add(
                findings,
                document,
                start + 1,
                "error",
                f"V8: {heading} list entry must start with a YYYY-MM-DD date",
            )
        if not any(start <= reference.line < end for reference in references):
            _add(
                findings,
                document,
                start + 1,
                "error",
                f"V8: {heading} list entry must cite a footnote",
            )


def _first_list_paragraph(tokens: list[markdown.Token], index: int, start: int) -> str:
    """Return the item's first paragraph text, excluding nested list paragraphs."""
    for token in tokens[index + 1 :]:
        if token.type == "list_item_close" and token.level == 1:
            break
        if (
            token.type == "inline"
            and token.level == 3
            and token.map is not None
            and token.map[0] == start
        ):
            return token.content
    return ""


def _check_as_of_citations(document: Document, findings: list[Finding]) -> None:
    """Require citations in as-of sentences within Markdown paragraph blocks."""
    mentions_by_line: dict[int, list[dates.AsOfMention]] = defaultdict(list)
    for mention in document.as_of_mentions:
        if mention.date is not None:
            mentions_by_line[mention.line].append(mention)
    references_by_line: dict[int, list[footnotes.Reference]] = defaultdict(list)
    for reference in document.footnotes.references:
        references_by_line[reference.line].append(reference)

    tokens = markdown.block_tokens(document.lines[document.body_start :])
    containers: list[str] = []
    table_search_positions: dict[int, int] = defaultdict(int)
    for token in tokens:
        if token.type == "inline" and token.map is not None:
            is_table_cell = any(name in {"td_open", "th_open"} for name in containers)
            in_paragraph = "paragraph_open" in containers
            if is_table_cell or in_paragraph:
                start = document.body_start + token.map[0]
                end = document.body_start + token.map[1]
                if any(line in document.footnotes.definition_lines for line in range(start, end)):
                    pass
                elif is_table_cell:
                    source_line = document.lines[start]
                    search_from = table_search_positions[start]
                    span = markdown.unescaped_span(source_line, token.content, search_from)
                    if span is not None:
                        cell_start, cell_end = span
                        table_search_positions[start] = cell_end
                        _check_as_of_block(
                            document,
                            findings,
                            source_line[cell_start:cell_end],
                            start,
                            cell_start,
                            mentions_by_line,
                            references_by_line,
                            table_cell=True,
                        )
                    elif any(
                        mention.date is not None
                        for line in range(start, end)
                        for mention in mentions_by_line.get(line, [])
                    ):
                        _add(
                            findings,
                            document,
                            start + 1,
                            "error",
                            "V8: table cell with an as-of date could not be located",
                        )
                else:
                    text = "\n".join(document.lines[start:end])
                    _check_as_of_block(
                        document,
                        findings,
                        text,
                        start,
                        0,
                        mentions_by_line,
                        references_by_line,
                        table_cell=False,
                    )
        if token.type.endswith("_open"):
            containers.append(token.type)
        elif token.type.endswith("_close"):
            opening = token.type.removesuffix("_close") + "_open"
            for index in range(len(containers) - 1, -1, -1):
                if containers[index] == opening:
                    containers.pop(index)
                    break


def _check_as_of_block(
    document: Document,
    findings: list[Finding],
    text: str,
    first_line: int,
    first_column: int,
    mentions_by_line: dict[int, list[dates.AsOfMention]],
    references_by_line: dict[int, list[footnotes.Reference]],
    *,
    table_cell: bool,
) -> None:
    """Check sentences in one paragraph or one table cell."""
    visible = markdown.mask_inline_hidden(text)
    mentions: list[tuple[int, dates.AsOfMention]] = []
    references: list[int] = []
    last_line = first_line + text.count("\n")
    for line in range(first_line, last_line + 1):
        line_start = _line_offset(text, line - first_line)
        for mention in mentions_by_line.get(line, []):
            column = mention.column - (first_column if table_cell else 0)
            if table_cell and not 0 <= column < len(text):
                continue
            offset = line_start + column
            if offset < len(visible) and visible[offset : offset + 5].casefold() == "as of":
                mentions.append((offset, mention))
        for reference in references_by_line.get(line, []):
            column = reference.column - (first_column if table_cell else 0)
            if table_cell and not 0 <= column < len(text):
                continue
            references.append(line_start + column)

    sentence_start = 0
    for boundary in _SENTENCE_END.finditer(visible):
        _check_as_of_sentence_range(
            document, findings, sentence_start, boundary.end(), mentions, references
        )
        sentence_start = boundary.end()
    _check_as_of_sentence_range(
        document, findings, sentence_start, len(visible), mentions, references
    )


def _line_offset(text: str, line: int) -> int:
    """Return the character offset of a zero-based line in joined block text."""
    if line == 0:
        return 0
    offset = 0
    for _ in range(line):
        newline = text.find("\n", offset)
        if newline < 0:
            return len(text)
        offset = newline + 1
    return offset


def _check_as_of_sentence_range(
    document: Document,
    findings: list[Finding],
    start: int,
    end: int,
    mentions: list[tuple[int, dates.AsOfMention]],
    references: list[int],
) -> None:
    """Report one uncited sentence at its first as-of mention."""
    sentence_mentions = [mention for offset, mention in mentions if start <= offset < end]
    if not sentence_mentions or any(start <= offset < end for offset in references):
        return
    _add(
        findings,
        document,
        sentence_mentions[0].line + 1,
        "error",
        "V8: sentence with an as-of date must cite a footnote",
    )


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
        if document.title is not None and document.title != document.h1:
            _add(
                findings,
                document,
                document.h1_positions[0] + 1,
                "warning",
                "front-matter title differs from H1",
            )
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
            _add(
                findings,
                document,
                1,
                "warning",
                f"article has {count} {unit} (max {maximum})",
                kind=f"article exceeds {maximum} {unit}",
            )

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
                kind=f"H2 exceeds {MAX_H2_LINES} lines",
            )
        if section.heading in seen_headings:
            _add(
                findings,
                document,
                section.start + 1,
                "warning",
                f"duplicate H2 text: {section.heading}",
                kind="duplicate H2 text",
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
    findings: list[Finding],
    document: Document,
    line: int,
    severity: str,
    message: str,
    *,
    kind: str | None = None,
) -> None:
    findings.append(Finding(document.path, line, severity, message, kind=kind))


def _finding_order(finding: Finding) -> tuple[str, int, int, str]:
    """Stable path and line order, with errors before warnings on the same line."""
    return (
        finding.path,
        finding.line,
        0 if finding.severity == "error" else 1,
        finding.message,
    )
