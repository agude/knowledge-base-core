"""Pure, byte-preserving edits to an article's sections.

The writer supplies whole sections as text; these functions decide where the text lands.
A section is an H2 with its H3s, or one H3, as model.parse numbers them. Every function
takes an article's text and returns the edited text and the line span of what it wrote.
Lines outside the edited span and footnote definitions keep their bytes.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from dataclasses import replace as replace_fields
from typing import Literal

from kb import model
from kb.footnotes import Definition
from kb.model import Document, LineSpan, Section

Placement = Literal["after", "before"]


class EditError(ValueError):
    """An edit cannot be applied without guessing."""


@dataclass(frozen=True)
class Edited:
    """The edited text and the zero-based span of the lines the edit wrote."""

    text: str
    written: LineSpan | None


@dataclass(frozen=True)
class Heading:
    """One H2 or H3 in writer text: its line index in the block and level."""

    index: int
    level: int


@dataclass(frozen=True)
class Block:
    """Writer-supplied text as trimmed lines without endings, and its H2 and H3 headings."""

    lines: tuple[str, ...]
    headings: tuple[Heading, ...]


def edit_with_footnotes(text: str, edit: Callable[[str], Edited]) -> Edited:
    """Apply a section edit with the article's footnotes outside the edited ranges."""
    before = model.parse("", text)
    original = before.footnotes
    original_raw = model.split_raw_lines(text)
    edited = edit(_without_definitions(original_raw, original.definition_lines))
    after = model.parse("", edited.text)
    supplied = after.footnotes
    if not original.definitions and not supplied.definitions:
        return edited

    existing = {
        (definition.label, before.lines[definition.start : definition.end])
        for definition in original.definitions
    }
    additions: list[Definition] = []
    for definition in supplied.definitions:
        key = (definition.label, after.lines[definition.start : definition.end])
        if key in existing:
            # A section copied from kb read can include its existing citations.
            existing.remove(key)
        else:
            additions.append(definition)
    combined = replace_fields(supplied, definitions=(*original.definitions, *additions))
    used_before = original.used_labels(before.body_start, len(before.lines))
    used_after = combined.used_labels(after.body_start, len(after.lines))
    dropped = used_before - used_after
    kept = [
        original_raw[definition.start : definition.end]
        for definition in original.definitions
        if definition.label not in dropped
    ]
    raw = model.split_raw_lines(edited.text)
    kept.extend(raw[definition.start : definition.end] for definition in additions)
    return Edited(
        _write_definitions(raw, supplied.definition_lines, kept),
        _without_definition_span(edited.written, supplied.definition_lines),
    )


def _without_definitions(raw: Sequence[str], occupied: frozenset[int]) -> str:
    return "".join(line for index, line in enumerate(raw) if index not in occupied)


def _write_definitions(
    raw: Sequence[str], occupied: frozenset[int], definitions: Sequence[Sequence[str]]
) -> str:
    ending = _ending(raw)
    body = model.split_raw_lines(_without_definitions(raw, occupied))
    while body and not body[-1].strip():
        body.pop()
    if body and not body[-1].endswith(("\n", "\r")):
        body[-1] += ending
    for definition in definitions:
        if body:
            body.append(ending)
        body.extend(definition)
        if not body[-1].endswith(("\n", "\r")):
            body[-1] += ending
    return "".join(body)


def _without_definition_span(span: LineSpan | None, occupied: frozenset[int]) -> LineSpan | None:
    if span is None:
        return None
    start = span.start - sum(index < span.start for index in occupied)
    end = span.end - sum(index < span.end for index in occupied)
    return LineSpan(start, end) if start < end else None


def parse_block(text: str) -> Block:
    """Parse writer text; refuse text that cannot be placed safely."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = model.split_lines(text)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        raise EditError("the text on stdin is empty")
    if model.is_rule(lines[0]):
        raise EditError("the text must not start with a front matter delimiter")
    # A leading blank line keeps the parser from reading a "---" pair as front matter.
    document = model.parse("block.md", "\n".join(["", *lines]) + "\n")
    if document.unclosed_fence_start is not None:
        raise EditError("the text has an unclosed code fence")
    headings: list[Heading] = []
    for index in sorted(document.heading_lines):
        parsed = model.heading(document.lines[index])
        assert parsed is not None
        level, _ = parsed
        if level == 1:
            raise EditError("the text must not contain an H1")
        if level in (2, 3):
            headings.append(Heading(index - 1, level))
    return Block(tuple(lines), tuple(headings))


def _sections_block(text: str) -> Block:
    """A block that is one or more whole sections, starting with an H2 or H3 heading."""
    block = parse_block(text)
    if not block.headings or block.headings[0].index != 0:
        raise EditError("the text must start with an H2 or H3 heading")
    if block.headings[0].level == 3 and any(item.level == 2 for item in block.headings):
        raise EditError("text that starts with an H3 must not contain an H2")
    return block


def section(document: Document, key: str) -> Section:
    """The numbered section, or EditError."""
    found = document.section(key)
    if found is None:
        raise EditError(f"no section {key}")
    return found


def replace(text: str, key: str, replacement: str) -> Edited:
    """Replace a whole section with one or more sections of the same level."""
    document = model.parse("", text)
    target = section(document, key)
    block = _sections_block(_without_legacy_markers(replacement))
    if block.headings[0].level != target.level:
        raise EditError(f"section {key} is an H{target.level}; the text must start with one")
    return _splice(text, document, target.start, target.end, block.lines)


def append(text: str, key: str, addition: str) -> Edited:
    """Append paragraphs to the end of a section's own text, before any H3 it holds."""
    document = model.parse("", text)
    target = section(document, key)
    block = parse_block(addition)
    if block.headings:
        raise EditError("appended text must not contain H2 or H3 headings; use insert")
    own_end = next(
        (item.start for item in document.sections if item.parent == target.key),
        target.end,
    )
    position = own_end
    while position > target.start + 1 and not document.lines[position - 1].strip():
        position -= 1
    return _splice(text, document, position, position, block.lines)


def replace_top(text: str, replacement: str) -> Edited:
    """Replace the lead: the text between the H1 (or the front matter) and the first H2.

    The H1 stays. The lead is prose, so the text must not contain H2 or H3 headings.
    """
    document = model.parse("", text)
    block = _lead_block(_without_legacy_markers(replacement), "replace")
    return _splice(text, document, _lead_start(document), document.top_end, block.lines)


def _without_legacy_markers(text: str) -> str:
    """Drop complete marker lines from replacement text outside code fences."""
    # Replacement text has no front matter.
    document = model.parse("", "\n" + text.replace("\r\n", "\n").replace("\r", "\n"))
    markers = {
        index
        for comment in document.metadata_comments
        if not comment.diagnostics
        for index in range(comment.span.start, comment.span.end)
    }
    return "\n".join(line for index, line in enumerate(document.lines) if index not in markers)


def append_top(text: str, addition: str) -> Edited:
    """Append paragraphs to the end of the lead, before the first H2."""
    document = model.parse("", text)
    block = _lead_block(addition, "append")
    start = _lead_start(document)
    position = document.top_end
    while position > start and not document.lines[position - 1].strip():
        position -= 1
    return _splice(text, document, position, position, block.lines)


def _lead_start(document: Document) -> int:
    """The first line of the lead: after the H1 when the top holds one.

    Without an H1 the lead starts at its first nonblank line, so the blank lines after
    the front matter stay.
    """
    h1 = next((index for index in document.h1_positions if index < document.top_end), None)
    if h1 is not None:
        return h1 + 1
    start = document.body_start
    while start < document.top_end and not document.lines[start].strip():
        start += 1
    return start


def _lead_block(text: str, action: str) -> Block:
    """Writer text for the lead, which must not contain H2 or H3 headings."""
    block = parse_block(text)
    if block.headings:
        raise EditError(f"text to {action} at top must not contain H2 or H3 headings")
    return block


def insert(text: str, anchor: str, placement: Placement, addition: str) -> Edited:
    """Insert one or more new sections after or before an anchor section, or after top."""
    document = model.parse("", text)
    block = _sections_block(addition)
    position = _position(document, anchor, placement, block.headings[0].level)
    return _splice(text, document, position, position, block.lines)


def move(text: str, key: str, anchor: str, placement: Placement) -> Edited:
    """Move a whole section after or before an anchor section, or after top."""
    document = model.parse("", text)
    target = section(document, key)
    if anchor == key:
        raise EditError("a section cannot be moved relative to itself")
    position = _position(document, anchor, placement, target.level)
    if target.start < position < target.end:
        raise EditError("a section cannot be moved inside itself")
    lines = _trim(document.lines[target.start : target.end])
    removed = _splice(text, document, target.start, target.end, ())
    if position >= target.end:
        position -= target.end - target.start
    return _splice(removed.text, model.parse("", removed.text), position, position, lines)


def remove(text: str, key: str) -> Edited:
    """Delete a whole section."""
    document = model.parse("", text)
    target = section(document, key)
    return _splice(text, document, target.start, target.end, ())


def _position(document: Document, anchor: str, placement: Placement, level: int) -> int:
    """The line index where a section of this level goes relative to the anchor."""
    if anchor == "top":
        if placement != "after" or level != 2:
            raise EditError("only an H2 can go --after top")
        return document.top_end
    target = section(document, anchor)
    if level == 2 and target.level != 2:
        raise EditError("an H2 must be placed relative to an H2")
    if level == 3 and target.level == 2 and placement == "before":
        raise EditError("an H3 goes --after an H2, as its last H3, or relative to an H3")
    return target.end if placement == "after" else target.start


def _splice(text: str, document: Document, start: int, end: int, lines: Sequence[str]) -> Edited:
    """Replace lines start:end with lines, keeping one blank line around the new text."""
    raw = model.split_raw_lines(text)
    ending = _ending(raw)
    if raw and not raw[-1].endswith(("\n", "\r")):
        raw[-1] += ending
    new = list(_trim(lines))
    before = raw[:start]
    after = raw[end:]
    if not new and not after:
        while len(before) > document.body_start and not before[-1].strip():
            before.pop()
    lead = bool(new and before and before[-1].strip() and start > document.body_start)
    trail = bool(new and after and after[0].strip())
    middle = [f"{line}{ending}" for line in ([""] if lead else []) + new + ([""] if trail else [])]
    written_start = len(before) + (1 if lead else 0)
    span = LineSpan(written_start, written_start + len(new)) if new else None
    return Edited("".join(before + middle + after), span)


def _trim(lines: Sequence[str]) -> tuple[str, ...]:
    """Lines without leading or trailing blank lines."""
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return tuple(lines[start:end])


def _ending(raw: Sequence[str]) -> str:
    """The article's line ending, read from its first line that has one."""
    for line in raw:
        if line.endswith("\r\n"):
            return "\r\n"
        if line.endswith("\n"):
            return "\n"
    return "\n"
