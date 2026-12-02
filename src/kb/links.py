"""Read inline and reference-style Markdown links from articles."""

import posixpath
import re
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import TypedDict, cast
from urllib.parse import unquote

from kb import locators, markdown, model
from kb.model import Document

_DEFINITION = re.compile(r" {0,3}\[((?:\\.|[^\]\\])+)\]:[ \t]*(.*)")
_ESCAPED_PUNCTUATION = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\]\\^_`{|}~])")
_EXTERNAL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_DESTINATION_SUFFIX = re.compile(r"[?#]")


@dataclass(frozen=True)
class DestinationSpan:
    """The destination text, excluding angle brackets, at zero-based source offsets."""

    text: str
    line: int
    start: int
    end: int


@dataclass(frozen=True)
class _ReferenceUse:
    label: str
    start: tuple[int, int]
    end: tuple[int, int]


@dataclass(frozen=True)
class _LinkUse:
    """The full source span and visible label span of one Markdown link."""

    start: tuple[int, int]
    end: tuple[int, int]
    label_start: tuple[int, int]
    label_end: tuple[int, int]


_Target = tuple[int, DestinationSpan, _ReferenceUse | None, _LinkUse | None]


class _Definition(TypedDict):
    href: str
    title: str
    map: list[int]


@dataclass(frozen=True)
class Reference:
    """One Markdown link at a one-based source line."""

    source_path: str
    line: int
    destination: str
    span: DestinationSpan
    use: _ReferenceUse | None = None
    link: _LinkUse | None = None

    def local_target(self, *, decode_percent_escapes: bool = False) -> locators.Locator | None:
        """A relative target joined to the source directory, before filesystem resolution."""
        path, suffix = split_destination(self.destination)
        _, separator, fragment = suffix.partition("#")
        if decode_percent_escapes:
            path, fragment = unquote(path), unquote(fragment)
        if path.startswith("/") or PureWindowsPath(path).is_absolute():
            return None
        if _EXTERNAL_SCHEME.match(self.destination):
            return None
        source = PurePosixPath(self.source_path)
        target = str(source.parent / path) if path else self.source_path
        return locators.Locator(target, fragment if separator else None)


def split_destination(destination: str) -> tuple[str, str]:
    """Separate a link's path from its literal query and fragment suffix."""
    match = _DESTINATION_SUFFIX.search(destination)
    if match is None:
        return destination, ""
    return destination[: match.start()], destination[match.start() :]


def references(document: Document) -> list[Reference]:
    """Return Markdown links in the body, including footnote definitions."""
    link_lines = [""] * document.body_start + list(document.lines[document.body_start :])
    for index in document.fenced_lines | document.footnotes.definition_code_lines:
        link_lines[index] = ""
    for comment in document.metadata_comments:
        if comment.closed:
            last = comment.span.end - 1
            link_lines[comment.span.start : last] = [""] * (last - comment.span.start)
            hidden, delimiter, visible = link_lines[last].partition("-->")
            link_lines[last] = " " * (len(hidden) + len(delimiter)) + visible

    multiline: dict[int, list[int]] = {}
    for token in markdown.block_tokens(document.lines[document.body_start :]):
        if token.map is None:
            continue
        start, end = (document.body_start + index for index in token.map)
        if token.type in {"fence", "code_block"}:
            link_lines[start:end] = [""] * (end - start)
        elif token.type in {"inline", "html_block"}:
            block = "\n".join(link_lines[start:end])
            link_lines[start:end] = markdown.mask_inline_hidden(block).split("\n")
            if token.type == "inline" and "\n" in token.content:
                columns = [
                    line.find(part)
                    for line, part in zip(
                        document.lines[start:end], token.content.split("\n"), strict=False
                    )
                ]
                if all(column >= 0 for column in columns):
                    multiline[start] = columns
    visible_lines = [markdown.mask_inline_hidden(line) for line in link_lines]
    return [
        Reference(document.path, line, target.text, target, use, link)
        for line, target, use, link in _destinations(visible_lines, multiline)
    ]


def strip_links_outside_export(document: Document, text: str) -> str:
    """Replace local links outside the exported areas with their visible label text."""
    line_starts = [0]
    for line in text.splitlines(keepends=True):
        line_starts.append(line_starts[-1] + len(line))

    def offset(location: tuple[int, int]) -> int:
        line, column = location
        return line_starts[line] + column

    edits: list[tuple[int, int, str]] = []
    for reference in references(document):
        link = reference.link
        if link is None:
            continue
        target = reference.local_target(decode_percent_escapes=True)
        if target is None:
            continue
        normalized = posixpath.normpath(target.path)
        if normalized in {".", "knowledge", "sources"} or normalized.startswith(
            ("knowledge/", "sources/")
        ):
            continue
        edits.append(
            (
                offset(link.start),
                offset(link.end),
                text[offset(link.label_start) : offset(link.label_end)],
            )
        )
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _reference_definitions(
    document: Document,
) -> tuple[dict[str, _Definition], list[_Definition]]:
    environment: dict[str, object] = {}
    markdown.block_tokens(document.lines[document.body_start :], environment)
    return (
        cast(dict[str, _Definition], environment.get("references", {})),
        cast(list[_Definition], environment.get("duplicate_refs", [])),
    )


def reference_definition_spans(document: Document) -> list[model.LineSpan]:
    """Return the source ranges of reference-style link definitions."""
    definitions, duplicates = _reference_definitions(document)
    spans = []
    for definition in (*definitions.values(), *duplicates):
        start, end = definition["map"]
        spans.append(model.LineSpan(document.body_start + start, document.body_start + end))
    return sorted(spans, key=lambda span: span.start)


def inline_reference_links(
    document: Document, text: str, *, moved_lines: set[int] | None = None
) -> str:
    """Make reference links self-contained before their article is split or merged.

    Keep source line numbers stable for heading and footnote placement.
    """
    definitions, duplicates = _reference_definitions(document)
    if not definitions:
        return text
    by_label = {_label(label): definition for label, definition in definitions.items()}
    lines = model.split_raw_lines(text)
    uses = (ref.use for ref in references(document) if ref.use is not None)
    for use in sorted(uses, key=lambda item: item.start, reverse=True):
        definition = by_label.get(use.label)
        if definition is None:
            continue
        title = definition["title"].replace("\n", " ").replace("&", "&amp;").replace('"', "&quot;")
        suffix = f' "{title}"' if title else ""
        first_line, start = use.start
        last_line, end = use.end
        if moved_lines is not None and not moved_lines.issuperset(range(first_line, last_line + 1)):
            continue
        replacement = f"(<{definition['href']}>{suffix})"
        if first_line == last_line:
            lines[first_line] = lines[first_line][:start] + replacement + lines[first_line][end:]
        else:
            lines[first_line] = lines[first_line][:start] + replacement + _ending(lines[first_line])
            for index in range(first_line + 1, last_line):
                lines[index] = _ending(lines[index])
            lines[last_line] = lines[last_line][end:]

    # Definitions from the moved file must not change the meaning of labels in
    # the destination, including labels that were previously undefined.
    for definition in (*definitions.values(), *duplicates):
        start_line, end_line = definition["map"]
        for index in range(document.body_start + start_line, document.body_start + end_line):
            lines[index] = _ending(lines[index])
    if lines and not lines[-1]:
        lines[-1] = "\n"
    return "".join(lines)


def _ending(line: str) -> str:
    return line[len(line.rstrip("\r\n")) :]


def destinations(lines: Sequence[str]) -> list[tuple[int, str]]:
    """Return one-based use locations and targets; definitions may follow their uses.

    The caller blanks front matter, fences, metadata, and inline code. Reference
    labels ignore case and collapse whitespace; their first definition wins.
    """
    return [(line, target.text) for line, target, _, _ in _destinations(lines)]


def _destinations(
    lines: Sequence[str], multiline: dict[int, list[int]] | None = None
) -> list[_Target]:
    definitions: dict[str, DestinationSpan] = {}
    definition_lines: set[int] = set()
    for line_index, line in enumerate(lines):
        if line_index in definition_lines:
            continue
        match = _DEFINITION.fullmatch(line)
        if match is None or match.group(1).startswith("^"):
            continue
        target_line = line_index
        start = match.start(2)
        if not match[2]:
            environment: dict[str, object] = {}
            markdown.block_tokens(lines[line_index : line_index + 2], environment)
            if "references" not in environment:
                continue
            target_line += 1
            line = lines[target_line]
            start = _skip_space(line, 0)
        target = _destination(line, start, target_line)
        if target is not None:
            definitions.setdefault(_label(match.group(1)), target[0])
            definition_lines.update(range(line_index, target_line + 1))

    found: list[_Target] = []
    blocks = multiline or {}
    line_index = 0
    while line_index < len(lines):
        columns = blocks.get(line_index, [0])
        if line_index not in definition_lines:
            block = [
                "" if index in definition_lines else lines[index][column:]
                for index, column in enumerate(columns, line_index)
            ]
            found.extend(_block_targets(block, columns, line_index, definitions))
        line_index += len(columns)
    return found


def _block_targets(
    lines: list[str], columns: list[int], first: int, definitions: dict[str, DestinationSpan]
) -> list[_Target]:
    """Scan a block and map its offsets back to the original lines and columns."""
    starts = [0]
    for line in lines[:-1]:
        starts.append(starts[-1] + len(line) + 1)

    def locate(offset: int) -> tuple[int, int]:
        line = bisect_right(starts, offset) - 1
        return first + line, columns[line] + offset - starts[line]

    return _inline_targets("\n".join(lines), locate, definitions)


def _inline_targets(
    line: str, locate: Callable[[int], tuple[int, int]], definitions: dict[str, DestinationSpan]
) -> list[_Target]:
    """Read balanced link text and its inline target or reference label."""
    found: list[_Target] = []
    index = 0
    while index < len(line):
        if line[index] == "\\":
            index += 2
            continue
        if line[index] != "[":
            index += 1
            continue
        closing = _closing_bracket(line, index)
        if closing is None:
            index += 1
            continue
        label = line[index + 1 : closing]
        after = closing + 1
        use_line = locate(index)[0] + 1
        if after < len(line) and line[after] == "(":
            inline = _inline_target(line, after + 1)
            if inline is not None:
                target, link_end = inline
                target_line, column = locate(target.start)
                span = DestinationSpan(
                    target.text, target_line, column, column + target.end - target.start
                )
                link = _link_use(line, index, closing, link_end, locate)
                found.append((use_line, span, None, link))
                index = link_end
                continue
        if after < len(line) and line[after] == "[":
            reference_end = _closing_bracket(line, after)
            if reference_end is not None:
                label = line[after + 1 : reference_end] or label
                after = reference_end + 1
        reference_target = definitions.get(_label(label))
        if reference_target is not None:
            use = _ReferenceUse(_label(label), locate(closing + 1), locate(after))
            link = _link_use(line, index, closing, after, locate)
            found.append((use_line, reference_target, use, link))
            index = after
        else:
            index += 1
    return found


def _link_use(
    text: str,
    opening: int,
    closing: int,
    end: int,
    locate: Callable[[int], tuple[int, int]],
) -> _LinkUse:
    """Map link delimiters and label bounds to source coordinates."""
    image = opening > 0 and text[opening - 1] == "!"
    if image and opening > 1 and text[opening - 2] == "\\":
        image = False
    full_start = opening - 1 if image else opening
    return _LinkUse(locate(full_start), locate(end), locate(opening + 1), locate(closing))


def _closing_bracket(text: str, start: int) -> int | None:
    """Find the matching bracket, skipping escaped punctuation and nested labels."""
    depth = 1
    index = start + 1
    while index < len(text):
        character = text[index]
        if character == "\\":
            index += 2
            continue
        if character == "[":
            depth += 1
        elif character == "]":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _inline_target(text: str, start: int) -> tuple[DestinationSpan, int] | None:
    """Read a destination followed by an optional title and the closing parenthesis."""
    start = _skip_space(text, start)
    target = _destination(text, start, 0)
    if target is None:
        return None
    destination, end = target
    index = _skip_space(text, end)
    if index > end and index < len(text) and text[index] in "\"'(":
        closing = ")" if text[index] == "(" else text[index]
        index += 1
        while index < len(text) and text[index] != closing:
            index += 2 if text[index] == "\\" else 1
        if index == len(text):
            return None
        index = _skip_space(text, index + 1)
    if index < len(text) and text[index] == ")":
        return destination, index + 1
    return None


def _destination(text: str, start: int, line: int) -> tuple[DestinationSpan, int] | None:
    """Read an angle-delimited target or a bare target with balanced parentheses."""
    index = start
    angled = index < len(text) and text[index] == "<"
    if angled:
        index += 1
        start = index
    depth = 0
    while index < len(text):
        character = text[index]
        if character == "\\" and index + 1 < len(text) and text[index + 1] != "\n":
            index += 2
            continue
        if angled:
            if character == ">":
                return DestinationSpan(_unescape(text[start:index]), line, start, index), index + 1
            if character in "<\n":
                return None
        elif character.isspace() or (character == ")" and depth == 0):
            break
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        index += 1
    if angled or depth:
        return None
    return DestinationSpan(_unescape(text[start:index]), line, start, index), index


def _skip_space(text: str, index: int) -> int:
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _label(text: str) -> str:
    return " ".join(text.split()).casefold()


def _unescape(text: str) -> str:
    return _ESCAPED_PUNCTUATION.sub(r"\1", text)
