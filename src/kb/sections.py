"""Pure, byte-preserving edits to an article's sections.

The writer supplies whole sections as text; these functions decide where the text lands.
A section is an H2 with its H3s, or one H3, as model.parse numbers them. Every function
takes an article's text and returns the edited text and the line span of what it wrote.
Lines outside the edited span and footnote definitions keep their bytes.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from dataclasses import replace as replace_fields
from typing import Literal

from kb import markdown, model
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


def edit_with_footnotes(
    text: str,
    edit: Callable[[str], Edited],
    *,
    tight_additions: bool = False,
) -> Edited:
    """Apply a section edit with article footnotes outside the edited ranges."""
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
    previous_end = 0
    for note in additions:
        separator = raw[previous_end : note.start]
        if tight_additions and footer:
            separator = []
        _append_definition(footer, raw[note.start : note.end], separator, ending)
        previous_end = note.end

    removed = _definition_removals(raw, supplied.definitions)
    article = _without_definitions(raw, removed)
    if footer:
        if article and article[-1].strip():
            if not article[-1].endswith(("\n", "\r")):
                article[-1] += ending
            article.append(ending)
        article.extend(footer)
    return Edited("".join(article), _without_definition_span(edited.written, removed))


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


def _append_definition(
    footer: list[str], body: Sequence[str], separator: Sequence[str], ending: str
) -> None:
    if footer:
        footer.extend([ending] if any(line.strip() for line in separator) else separator)
    footer.extend(body)
    if not footer[-1].endswith(("\n", "\r")):
        footer[-1] += ending


def _without_definition_span(span: LineSpan | None, occupied: set[int]) -> LineSpan | None:
    if span is None:
        return None
    start = span.start - sum(index < span.start for index in occupied)
    end = span.end - sum(index < span.end for index in occupied)
    return LineSpan(start, end) if start < end else None


def check_prose(text: str) -> None:
    """Refuse a heading or unclosed fence in a section summary."""
    if parse_block(text).headings:
        raise EditError("a section summary must contain prose without headings")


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


def supersede(
    text: str,
    key: str,
    replacement: str,
    history_entry: str,
    label: str,
    definition: str | None,
) -> Edited:
    """Replace one section and add a cited History list item and footnote definition."""
    definition = supersede_definition(text, label, definition)
    return edit_with_footnotes(
        text,
        lambda article: _supersede_without_footnotes(
            article, key, replacement, history_entry, label, definition
        ),
        tight_additions=True,
    )


def _supersede_without_footnotes(
    text: str,
    key: str,
    replacement: str,
    history_entry: str,
    label: str,
    definition: str | None,
) -> Edited:
    """Apply supersede to article text with all definitions temporarily removed."""
    source = model.parse("", text)
    if key == "top":
        raise EditError("supersede cannot target #top; choose a numbered section")
    target = section(source, key)
    if target.level == 2 and target.heading.casefold() == "history":
        raise EditError("supersede cannot target the ## History section")
    block = parse_block(replacement)
    if block.headings:
        raise EditError("supersede text must be section body without H2 or H3 headings")
    own_end = _own_text_end(source, target)
    replaced = _splice(text, source, target.start + 1, own_end, block.lines)
    written = replaced.written
    document = model.parse("", replaced.text)
    history = _h2_named(document, "History")
    if history is not None:
        history_edit = _append_list_item(replaced.text, history.key, history_entry)
    else:
        related = _h2_named(document, "Related")
        if related is not None:
            history_edit = insert(
                replaced.text,
                related.key,
                "before",
                f"## History\n\n{history_entry}",
            )
        else:
            last_h2 = next(item for item in reversed(document.sections) if item.level == 2)
            history_edit = insert(
                replaced.text,
                last_h2.key,
                "after",
                f"## History\n\n{history_entry}",
            )
    written = _shift_written(written, replaced.text, history_edit)

    if definition is None:
        return Edited(history_edit.text, written)
    history_document = model.parse("", history_edit.text)
    history_section = _h2_named(history_document, "History")
    assert history_section is not None
    definition_edit = append(history_edit.text, history_section.key, f"[^{label}]: {definition}")
    written = _shift_written(written, history_edit.text, definition_edit)
    return Edited(definition_edit.text, written)


def supersede_definition(text: str, label: str, definition: str | None) -> str | None:
    """Reuse an identical footnote definition or refuse to change an existing label."""
    if definition is None:
        return None
    document = model.parse("", text)
    existing = next(
        (item for item in document.footnotes.definitions if item.label == label.casefold()),
        None,
    )
    if existing is None:
        return definition
    if _definition_body(document, existing) != definition:
        raise EditError(f"footnote [^{label}] already has a different definition")
    return None


def _definition_body(document: Document, definition: Definition) -> str:
    """Return a footnote's text without its label or continuation indentation."""
    marker = f"[^{definition.label}]:"
    first = document.lines[definition.start]
    if not first.startswith(marker):
        return ""
    lines = [first[len(marker) :].lstrip()]
    for line in document.lines[definition.start + 1 : definition.end]:
        lines.append(line[4:] if line.startswith("    ") else line.lstrip())
    return "\n".join(lines).rstrip()


def _h2_named(document: Document, name: str) -> Section | None:
    """Return the first H2 whose heading matches this name without case."""
    return next(
        (
            item
            for item in document.sections
            if item.level == 2 and item.heading.casefold() == name.casefold()
        ),
        None,
    )


def _own_text_end(document: Document, target: Section) -> int:
    """The line where this section's own text ends, before its first H3 child."""
    return next(
        (item.start for item in document.sections if item.parent == target.key),
        target.end,
    )


def _append_list_item(text: str, key: str, addition: str) -> Edited:
    """Append one list item, retaining the final list's marker and tightness."""
    document = model.parse("", text)
    target = section(document, key)
    own_end = _own_text_end(document, target)
    position = own_end
    while position > target.start + 1 and not document.lines[position - 1].strip():
        position -= 1
    style = _final_list_style(document, target, position)
    lines = parse_block(addition).lines
    tight_before = False
    if style is not None:
        marker, tight_before = style
        lines = _replace_list_marker(lines, marker)
    return _splice(text, document, position, position, lines, tight_before=tight_before)


def _final_list_style(
    document: Document, target: Section, position: int
) -> tuple[str, bool] | None:
    """Return the final top-level list's next marker and whether the list is tight."""
    tokens = markdown.block_tokens(document.lines[document.body_start :])
    local_end = position - document.body_start
    candidates = [
        (index, token)
        for index, token in enumerate(tokens)
        if token.type in {"bullet_list_open", "ordered_list_open"}
        and token.level == 0
        and token.map is not None
        and token.map[0] >= target.start - document.body_start
        and local_end <= token.map[1] <= _own_text_end(document, target) - document.body_start
        and all(
            not document.lines[line].strip()
            for line in range(position, document.body_start + token.map[1])
        )
    ]
    if not candidates:
        return None

    list_index, list_token = candidates[-1]
    assert list_token.map is not None
    items = [
        token
        for token in tokens[list_index + 1 :]
        if token.type == "list_item_open"
        and token.level == 1
        and token.map is not None
        and list_token.map[0] <= token.map[0] < list_token.map[1]
    ]
    if not items:
        return None

    if list_token.type == "bullet_list_open":
        marker = list_token.markup
    else:
        try:
            marker = f"{int(items[-1].info) + 1}{list_token.markup}"
        except ValueError:
            return None

    paragraphs = [
        token
        for token in tokens[list_index + 1 :]
        if token.type == "paragraph_open"
        and token.level == 2
        and token.map is not None
        and list_token.map[0] <= token.map[0] < list_token.map[1]
    ]
    return marker, all(token.hidden for token in paragraphs)


def _replace_list_marker(lines: Sequence[str], marker: str) -> tuple[str, ...]:
    """Replace an item's marker and adjust continuation indentation for its new width."""
    marker_match = re.match(r"(?P<indent>[ \t]*)(?:[-+*]|[0-9]+[.)])(?P<spacing>[ \t]+)", lines[0])
    if marker_match is None:
        raise EditError("History entry must start with a Markdown list marker")
    old_prefix = marker_match[0]
    new_prefix = marker_match["indent"] + marker + marker_match["spacing"]
    width_delta = len(new_prefix) - len(old_prefix)
    updated = [new_prefix + lines[0][len(old_prefix) :]]
    for line in lines[1:]:
        if width_delta > 0 and line.strip():
            line = " " * width_delta + line
        elif width_delta < 0 and line.strip():
            remove = min(-width_delta, len(line) - len(line.lstrip(" ")))
            line = line[remove:]
        updated.append(line)
    return tuple(updated)


def _shift_written(written: LineSpan | None, before: str, edit: Edited) -> LineSpan | None:
    """Keep a prior write span aligned when a later edit inserts lines before it."""
    if written is None or edit.written is None or edit.written.start > written.start:
        return written
    line_delta = len(model.split_lines(edit.text)) - len(model.split_lines(before))
    return LineSpan(written.start + line_delta, written.end + line_delta)


def append(text: str, key: str, addition: str) -> Edited:
    """Append paragraphs to the end of a section's own text, before any H3 it holds."""
    document = model.parse("", text)
    target = section(document, key)
    block = parse_block(addition)
    if block.headings:
        raise EditError("appended text must not contain H2 or H3 headings; use insert")
    own_end = _own_text_end(document, target)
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
    return strip_legacy_markers("\n" + text.replace("\r\n", "\n").replace("\r", "\n")).removeprefix(
        "\n"
    )


def strip_legacy_markers(text: str) -> str:
    """Drop parsed legacy section-marker lines outside code fences."""
    document = model.parse("", text.replace("\r\n", "\n").replace("\r", "\n"))
    if not document.metadata_comments:
        return "\n".join(document.lines)
    code_lines = markdown.code_block_lines(document.lines)
    markers = {
        index
        for comment in document.metadata_comments
        if not comment.diagnostics
        and not any(index in code_lines for index in range(comment.span.start, comment.span.end))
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


def _splice(
    text: str,
    document: Document,
    start: int,
    end: int,
    lines: Sequence[str],
    *,
    tight_before: bool = False,
) -> Edited:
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
    lead = bool(
        new and before and before[-1].strip() and start > document.body_start and not tight_before
    )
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
