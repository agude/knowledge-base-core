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
    """The edited text and the zero-based span of the lines the edit wrote.

    An edit that only deletes text inside a section writes no lines. It names that section
    in deleted_from: a section key, or "top" for the lead.
    """

    text: str
    written: LineSpan | None
    deleted_from: str | None = None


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
    removed = _definition_removals(original_raw, original.definitions)
    edited = edit("".join(_without_definitions(original_raw, removed)))
    after = model.parse("", edited.text)
    supplied = after.footnotes
    if not original.definitions and not supplied.definitions:
        return edited

    existing = {definition.label for definition in original.definitions}
    replacements: dict[str, Definition] = {}
    additions: list[Definition] = []
    for definition in supplied.definitions:
        if definition.label in existing and definition.label not in replacements:
            replacements[definition.label] = definition
        else:
            additions.append(definition)
    combined = replace_fields(
        supplied,
        definitions=(
            *(replacements.get(note.label, note) for note in original.definitions),
            *additions,
        ),
    )
    used_before = original.used_labels(before.body_start, len(before.lines))
    used_after = combined.used_labels(after.body_start, len(after.lines))
    dropped = used_before - used_after

    raw = model.split_raw_lines(edited.text)
    ending = _ending(raw)
    footer: list[str] = []
    previous_end = 0
    for note in original.definitions:
        if note.label in dropped:
            continue
        if replacement := replacements.get(note.label):
            body = raw[replacement.start : replacement.end]
        else:
            body = original_raw[note.start : note.end]
        separator = original_raw[previous_end : note.start]
        _append_definition(footer, body, separator, ending)
        previous_end = note.end
    _append_definitions(footer, raw, additions, ending)

    removed = _definition_removals(raw, supplied.definitions)
    article = _with_footer(_without_definitions(raw, removed), footer, ending)
    return replace_fields(
        edited,
        text="".join(article),
        written=_without_definition_span(edited.written, removed),
    )


def _definition_removals(raw: Sequence[str], definitions: Sequence[Definition]) -> set[int]:
    """Remove definition runs and one redundant blank at each resulting join."""
    spans: list[LineSpan] = []
    for note in definitions:
        if spans and not any(line.strip() for line in raw[spans[-1].end : note.start]):
            spans[-1] = LineSpan(spans[-1].start, note.end)
        else:
            spans.append(LineSpan(note.start, note.end))

    removed: set[int] = set()
    for span in spans:
        end = span.end
        if (
            span.start > 0
            and end < len(raw)
            and not (raw[span.start - 1].strip() or raw[end].strip())
        ):
            end += 1
        removed.update(range(span.start, end))
    return removed


def _without_definitions(raw: Sequence[str], occupied: set[int]) -> list[str]:
    return [line for index, line in enumerate(raw) if index not in occupied]


def _append_definitions(
    footer: list[str], raw: Sequence[str], definitions: Sequence[Definition], ending: str
) -> None:
    """Copy definitions from raw, keeping blank lines between neighbors as they are."""
    previous_end = 0
    for note in definitions:
        _append_definition(
            footer, raw[note.start : note.end], raw[previous_end : note.start], ending
        )
        previous_end = note.end


def _append_definition(
    footer: list[str], body: Sequence[str], separator: Sequence[str], ending: str
) -> None:
    if footer:
        footer.extend([ending] if any(line.strip() for line in separator) else separator)
    footer.extend(body)
    if not footer[-1].endswith(("\n", "\r")):
        footer[-1] += ending


def _with_footer(article: Sequence[str], footer: Sequence[str], ending: str) -> list[str]:
    """The article's raw lines followed by a blank line and the footnote definitions."""
    lines = list(article)
    if footer and lines and lines[-1].strip():
        if not lines[-1].endswith(("\n", "\r")):
            lines[-1] += ending
        lines.append(ending)
    return [*lines, *footer]


def _without_definition_span(span: LineSpan | None, occupied: set[int]) -> LineSpan | None:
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

    The H1 stays. The lead is prose, so the text must not contain H2 or H3 headings. A
    leading copy of the article's own H1, as kb read prints it, is dropped; a different H1
    is refused.
    """
    document = model.parse("", text)
    lead = _without_own_h1(_without_legacy_markers(replacement), document.h1)
    block = _lead_block(lead, "replace")
    return _splice(text, document, _lead_start(document), document.top_end, block.lines)


def _without_own_h1(text: str, h1: str | None) -> str:
    """The text without a first non-blank line that repeats the article's H1."""
    lines = text.split("\n")
    first = next((index for index, line in enumerate(lines) if line.strip()), None)
    if h1 is None or first is None or model.heading(lines[first]) != (1, h1):
        return text
    return "\n".join(lines[first + 1 :])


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


def substitute(text: str, key: str, old: str, new: str) -> Edited:
    """Replace the one literal occurrence of old inside a section or, with key "top", the lead.

    The search covers the section's lines after its heading, its H3s included, or the lead
    after the H1. Old must occur exactly once there. Newlines in old and new match the
    article's line ending. Footnote definitions in new go to the end of the article, and the
    rest of new replaces old. The edit must leave every H1, H2, and H3 as it was; a
    change to the outline belongs to replace.
    """
    if not old:
        raise EditError("--old must not be empty")
    document = model.parse("", text)
    ending = _ending(model.split_raw_lines(text))
    old = _with_ending(old, ending)
    position = _only_occurrence(text, document, key, old)
    prose, footer = _split_definitions(text[:position], old, _with_ending(new, ending), ending)
    article = text[:position] + prose + text[position + len(old) :]
    edited = "".join(_with_footer(model.split_raw_lines(article), footer, ending))
    if _outline(model.parse("", edited)) != _outline(document):
        raise EditError("the substitution changes a heading; use replace to change the outline")
    if not prose.strip():
        return Edited(edited, None, deleted_from=key)
    first = text.count("\n", 0, position)
    # A line break that ends the prose does not write the line after it.
    last = first + prose.rstrip("\r\n").count("\n") + 1
    return Edited(edited, LineSpan(first, last))


def _only_occurrence(text: str, document: Document, key: str, old: str) -> int:
    """The index in text of the one occurrence of old inside the section or the lead."""
    if key == "top":
        start, end = _lead_start(document), document.top_end
    else:
        target = section(document, key)
        start, end = target.start + 1, target.end
    raw = model.split_raw_lines(text)
    found = _occurrences("".join(raw[start:end]), old)
    where = "the lead" if key == "top" else f"section {key}"
    if not found:
        raise EditError(f"--old does not occur in {where}")
    if len(found) > 1:
        raise EditError(f"--old occurs {len(found)} times in {where}; it must occur once")
    return sum(len(line) for line in raw[:start]) + found[0]


def _split_definitions(before: str, old: str, new: str, ending: str) -> tuple[str, list[str]]:
    """Separate new into the prose that replaces old and its footnote definitions.

    The definitions are read after the text before the match, so an example inside a code
    fence stays where it is. They are read without the text after the match, because a
    definition that ends new would take the rest of the paragraph as its continuation.
    Indentation before the match stays in the article when new starts with a definition.
    """
    raw = model.split_raw_lines(before + new)
    first_new_line = before.count("\n")
    indent = before[before.rfind("\n") + 1 :]
    definitions = [
        note
        for note in model.parse("", before + new).footnotes.definitions
        if note.start >= first_new_line
    ]
    if not definitions:
        return new, []
    kept_before = len(before)
    if definitions[0].start == first_new_line:
        if indent.strip():
            raise EditError("--new completes a footnote definition; put the whole definition in it")
        raw[first_new_line] = raw[first_new_line][len(indent) :]
        kept_before -= len(indent)
    footer: list[str] = []
    _append_definitions(footer, raw, definitions, ending)
    kept = _without_definitions(raw, _definition_removals(raw, definitions))
    prose = "".join(kept)[kept_before:]
    if not "".join(raw[definitions[-1].end :]).strip():
        # The breaks that end the prose only set off the definitions. Keep old's instead.
        prose = prose.rstrip("\r\n") + old[len(old.rstrip("\r\n")) :]
    return prose, footer


def _with_ending(value: str, ending: str) -> str:
    """Writer text with its newlines in the article's line ending."""
    return value.replace("\r\n", "\n").replace("\r", "\n").replace("\n", ending)


def _occurrences(region: str, needle: str) -> list[int]:
    """Every start index of needle in region, overlapping matches included."""
    found: list[int] = []
    index = region.find(needle)
    while index != -1:
        found.append(index)
        index = region.find(needle, index + 1)
    return found


def _outline(document: Document) -> list[tuple[int, str]]:
    """The H1, H2, and H3 headings outside code fences, in order: the structure sub keeps."""
    outline: list[tuple[int, str]] = []
    for index in sorted(document.heading_lines):
        parsed = model.heading(document.lines[index])
        if parsed is not None and parsed[0] <= 3:
            outline.append(parsed)
    return outline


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
