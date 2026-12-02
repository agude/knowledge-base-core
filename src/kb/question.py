"""The question file: validation, serialization, and secret-refusal messages."""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from kb import corpus, locators, model, observation

REMOVE = "gap: remove or redact it, then run kb gap again"
RESOLVE_REMOVE = "resolve: remove or redact it, then run kb resolve again"


@dataclass(frozen=True)
class Claim:
    """One disputed value and the locator that supports it."""

    text: str
    source: str


class InvalidClaims(ValueError):
    """A question's claims field does not contain text/source entries."""


def kind(document: model.Document) -> str:
    """The question kind, with questions written before the field treated as gaps."""
    return document.scalar("kind") or "gap"


def disputed_index(
    root: Path,
    *,
    paths: Sequence[str] | None = None,
    documents: corpus.Documents | None = None,
) -> dict[str, tuple[str, ...]]:
    """Index open conflicts by target, reusing a caller's parsed-document cache when supplied."""
    question_paths = corpus.markdown_files(root, "questions/open") if paths is None else paths
    found: dict[str, list[str]] = {}
    for question_path in question_paths:
        if documents is None:
            raw = (root / question_path).read_bytes()
            document = model.parse_front_matter(question_path, corpus.decode_text(raw))
        else:
            document = documents.read(question_path)
        target = document.scalar("target")
        if kind(document) == "conflict" and target is not None and document.title:
            found.setdefault(target, []).append(document.title)
    return {target: tuple(titles) for target, titles in found.items()}


def cited_disputed_lines(
    document: model.Document,
    start: int,
    end: int,
    disputes: Mapping[str, tuple[str, ...]],
) -> list[str]:
    """Render a displayed range with cited notes and notices after every disputed heading."""
    notes = document.footnotes
    source_lines = [
        (index, line)
        for index, line in enumerate(document.lines[start:end], start)
        if index not in notes.definition_lines
    ]
    while source_lines and not source_lines[0][1].strip(" \t"):
        source_lines.pop(0)
    while source_lines and not source_lines[-1][1].strip(" \t"):
        source_lines.pop()
    lines = annotate_disputes(
        document,
        [line for _, line in source_lines],
        [index for index, _ in source_lines],
        disputes,
    )
    definitions = notes.cited_lines(document.lines, start, end)
    if definitions:
        lines.extend(("", *definitions))
    return lines


def annotate_disputes(
    document: model.Document,
    lines: list[str],
    source_lines: list[int | None],
    disputes: Mapping[str, tuple[str, ...]],
) -> list[str]:
    """Insert each conflict notice directly after its heading in displayed lines."""
    anchors = locators.heading_anchors(document)
    annotated: list[str] = []
    for line, source_line in zip(lines, source_lines, strict=True):
        annotated.append(line)
        if source_line is None or (slug := anchors.get(source_line)) is None:
            continue
        titles = disputes.get(f"{document.path}#{slug}", ())
        if not titles:
            continue
        heading = model.heading(document.lines[source_line])
        level = 1 if heading is None else heading[0]
        indent = "" if line == document.lines[source_line] else "  " * (level - 1)
        annotated.extend(f"{indent}Disputed: {title}" for title in titles)
    return annotated


def render(
    title: str,
    context: str,
    body: str,
    project: str,
    host: str,
    when: datetime,
    *,
    target: str | None = None,
    claims: Sequence[Claim] = (),
) -> str:
    """The question bytes, with the supplied context and observe-style attribution."""
    fields = (
        "---\n"
        f'title: "{observation.escape(title)}"\n'
        f'context: "{observation.escape(context)}"\n'
        "source: session\n"
        f'project: "{observation.escape(project)}"\n'
        f'host: "{observation.escape(host)}"\n'
        f"created: {observation.created_text(when)}\n"
    )
    if target is not None:
        fields += "kind: conflict\n"
        fields += f'target: "{observation.escape(target)}"\n'
        fields += "claims:\n"
        fields += "".join(
            "  - "
            + json.dumps(
                {"text": claim.text, "source": claim.source},
                ensure_ascii=False,
                separators=(",", ": "),
            )
            + "\n"
            for claim in claims
        )
    return f"{fields}---\n\n{body}\n"


def read_claims(document: model.Document) -> tuple[Claim, ...]:
    """Read the YAML flow-mapping entries stored in a conflict's claims list."""
    value = document.front.get("claims")
    if value is None or value == "":
        return ()
    if not isinstance(value, tuple):
        raise InvalidClaims("claims must be a list of one JSON object per line")
    claims = []
    for item in value:
        try:
            parsed = json.loads(item)
        except json.JSONDecodeError as error:
            raise InvalidClaims(
                "each claim must be one JSON object per line with text and source"
            ) from error
        if (
            not isinstance(parsed, dict)
            or set(parsed) != {"text", "source"}
            or not isinstance(parsed["text"], str)
            or not isinstance(parsed["source"], str)
            or not parsed["text"].strip()
            or not parsed["source"].strip()
        ):
            raise InvalidClaims("each claim must be one JSON object per line with text and source")
        claims.append(Claim(parsed["text"], parsed["source"]))
    return tuple(claims)


def scan_text(
    title: str,
    context: str,
    body: str,
    *,
    target: str | None = None,
    claims: Sequence[Claim] = (),
) -> str:
    """The supplied question fields in the line layout used by the secrets scanner."""
    fields = [("title", title), ("context", context)]
    if target is not None:
        fields.append(("target", target))
        for index, claim in enumerate(claims, start=1):
            fields.extend(
                ((f"claim {index} text", claim.text), (f"claim {index} source", claim.source))
            )
    text = "\n".join(f"{label}: {value}" for label, value in fields)
    return f"{text}\n\n{body}\n"


def scan_labels(target: str | None, claims: Sequence[Claim]) -> tuple[str, ...]:
    """The supplied field labels before the blank line in scan_text."""
    labels = ["title", "context"]
    if target is not None:
        labels.append("target")
        for index in range(1, len(claims) + 1):
            labels.extend((f"claim {index} text", f"claim {index} source"))
    return tuple(labels)


def refusal_lines(
    findings: Sequence[tuple[str, int]], fields: Sequence[str] = ("title", "context")
) -> list[str]:
    """Secret refusal messages that identify a field without printing its contents."""
    return [
        *[
            f"gap: refused: possible secret ({kind}) {location(line, fields)}"
            for kind, line in findings
        ],
        REMOVE,
    ]


def location(scan_line: int, fields: Sequence[str] = ("title", "context")) -> str:
    """The supplied field containing a finding in scan_text's line layout."""
    if 1 <= scan_line <= len(fields):
        return f"at {fields[scan_line - 1]}"
    if scan_line >= len(fields) + 2:
        return f"at body line {scan_line - len(fields) - 1}"
    raise ValueError(f"scan line {scan_line} holds no agent text")


def render_resolution(
    original: str,
    resolution: Literal["answered", "obsolete"],
    answer: str,
    destination: str | None,
    when: date,
) -> str:
    """Append resolution metadata and the answer while preserving the original text."""
    if resolution not in ("answered", "obsolete"):
        raise ValueError(f"unknown resolution: {resolution}")
    if (resolution == "answered") != (destination is not None):
        raise ValueError("answered resolutions need a destination; obsolete resolutions do not")

    bom, text = corpus.split_bom(original)
    document = model.parse("question.md", text)
    if not document.front_matter_opened or not document.front_matter_closed:
        raise model.FrontMatterEditError("front matter is missing or unclosed")
    existing = {"resolved", "resolution", "destination"}
    present = sorted({field.name for field in document.front_fields} & existing)
    if present:
        raise model.FrontMatterEditError("resolution fields already exist: " + ", ".join(present))

    resolved_date = when.isoformat()
    rendered = model.edit_front_matter(text, "resolved", resolved_date)
    rendered = model.edit_front_matter(rendered, "resolution", resolution)
    if destination is not None:
        rendered = model.edit_front_matter(rendered, "destination", destination, quoted=True)

    ending = _line_ending(rendered)
    trailing = re.search(r"((?:\r\n|\n|\r)+)$", rendered)
    if trailing is None:
        separator = ending * 2
    elif len(re.findall(r"\r\n|\n|\r", trailing.group(1))) == 1:
        separator = ending
    else:
        separator = ""
    section = f"## Resolution ({resolved_date}){ending}{ending}{answer}{ending}"
    return bom + rendered + separator + section


def resolution_scan_text(answer: str, destination: str | None) -> str:
    """Put the stored destination and answer on stable lines for secret detection."""
    return f"destination: {destination or ''}\n\n{answer}\n"


def resolution_refusal_lines(findings: Sequence[tuple[str, int]]) -> list[str]:
    """Report secret detectors and the answer or destination line without its contents."""
    lines = []
    for kind, line in findings:
        if line == 1:
            location = "at destination"
        elif line >= 3:
            location = f"at answer line {line - 2}"
        else:
            raise ValueError(f"scan line {line} holds no agent text")
        lines.append(f"resolve: refused: possible secret ({kind}) {location}")
    return [*lines, RESOLVE_REMOVE]


def _line_ending(text: str) -> str:
    """The last line ending in the original, or LF for a file without one."""
    endings = re.findall(r"\r\n|\n|\r", text)
    return endings[-1] if endings else "\n"
