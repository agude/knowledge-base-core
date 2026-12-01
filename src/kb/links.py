"""Read inline and reference-style Markdown links from articles."""

import re
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import unquote

from kb import locators, markdown
from kb.model import Document

_DEFINITION = re.compile(r" {0,3}\[((?:\\.|[^\]\\])+)\]:[ \t]*(.*)")
_ESCAPED_PUNCTUATION = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\]\\^_`{|}~])")
_EXTERNAL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass(frozen=True)
class DestinationSpan:
    """The destination text, excluding angle brackets, at zero-based source offsets."""

    text: str
    line: int
    start: int
    end: int


@dataclass(frozen=True)
class Reference:
    """One Markdown link at a one-based source line."""

    source_path: str
    line: int
    destination: str
    span: DestinationSpan

    def local_target(self, *, decode_percent_escapes: bool = False) -> locators.Locator | None:
        """A relative target joined to the source directory, before filesystem resolution."""
        path, separator, fragment = self.destination.partition("#")
        if decode_percent_escapes:
            path, fragment = unquote(path), unquote(fragment)
        if path.startswith("/") or PureWindowsPath(path).is_absolute():
            return None
        if _EXTERNAL_SCHEME.match(self.destination):
            return None
        source = PurePosixPath(self.source_path)
        target = str(source.parent / path) if path else self.source_path
        return locators.Locator(target, fragment if separator else None)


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
        Reference(document.path, line, target.text, target)
        for line, target in _destinations(visible_lines, multiline)
    ]


def destinations(lines: Sequence[str]) -> list[tuple[int, str]]:
    """Return one-based use locations and targets; definitions may follow their uses.

    The caller blanks front matter, fences, metadata, and inline code. Reference
    labels ignore case and collapse whitespace; their first definition wins.
    """
    return [(line, target.text) for line, target in _destinations(lines)]


def _destinations(
    lines: Sequence[str], multiline: dict[int, list[int]] | None = None
) -> list[tuple[int, DestinationSpan]]:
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

    found: list[tuple[int, DestinationSpan]] = []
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
) -> list[tuple[int, DestinationSpan]]:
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
) -> list[tuple[int, DestinationSpan]]:
    """Read balanced link text and its inline target or reference label."""
    found: list[tuple[int, DestinationSpan]] = []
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
                target, index = inline
                target_line, column = locate(target.start)
                span = DestinationSpan(
                    target.text, target_line, column, column + target.end - target.start
                )
                found.append((use_line, span))
                continue
        if after < len(line) and line[after] == "[":
            reference_end = _closing_bracket(line, after)
            if reference_end is not None:
                label = line[after + 1 : reference_end] or label
                after = reference_end + 1
        reference_target = definitions.get(_label(label))
        if reference_target is not None:
            found.append((use_line, reference_target))
            index = after
        else:
            index += 1
    return found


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
