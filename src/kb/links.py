"""Read inline and reference-style Markdown links from articles."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import unquote

from kb import locators, markdown
from kb.model import Document

_DEFINITION = re.compile(r" {0,3}\[((?:\\.|[^\]\\])+)\]:[ \t]*(.*)")
_ESCAPED_PUNCTUATION = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\]\\^_`{|}~])")
_EXTERNAL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass(frozen=True)
class Reference:
    """One Markdown link at a one-based source line."""

    source_path: str
    line: int
    destination: str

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
            link_lines[last] = link_lines[last].partition("-->")[2]

    for token in markdown.block_tokens(document.lines[document.body_start :]):
        if token.map is None:
            continue
        start, end = (document.body_start + index for index in token.map)
        if token.type in {"fence", "code_block"}:
            link_lines[start:end] = [""] * (end - start)
        elif token.type in {"inline", "html_block"}:
            block = "\n".join(link_lines[start:end])
            link_lines[start:end] = markdown.mask_inline_hidden(block).split("\n")
    visible_lines = [markdown.mask_inline_hidden(line) for line in link_lines]
    return [Reference(document.path, line, target) for line, target in destinations(visible_lines)]


def destinations(lines: Sequence[str]) -> list[tuple[int, str]]:
    """Return one-based use locations and targets; definitions may follow their uses.

    The caller blanks front matter, fences, metadata, and inline code. Reference
    labels ignore case and collapse whitespace; their first definition wins.
    """
    definitions: dict[str, str] = {}
    definition_lines: set[int] = set()
    for line_index, line in enumerate(lines):
        match = _DEFINITION.fullmatch(line)
        if match is None or match.group(1).startswith("^"):
            continue
        target = _destination(match.group(2), 0)
        if target is not None:
            definitions.setdefault(_label(match.group(1)), target[0])
            definition_lines.add(line_index)

    found: list[tuple[int, str]] = []
    for line_index, line in enumerate(lines):
        if line_index not in definition_lines:
            found.extend((line_index + 1, target) for target in _line_targets(line, definitions))
    return found


def _line_targets(line: str, definitions: dict[str, str]) -> list[str]:
    """Read balanced link text and its inline target or reference label."""
    found: list[str] = []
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
        if after < len(line) and line[after] == "(":
            inline = _inline_target(line, after + 1)
            if inline is not None:
                target, index = inline
                found.append(target)
                continue
        if after < len(line) and line[after] == "[":
            reference_end = _closing_bracket(line, after)
            if reference_end is not None:
                label = line[after + 1 : reference_end] or label
                after = reference_end + 1
        reference_target = definitions.get(_label(label))
        if reference_target is not None:
            found.append(reference_target)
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


def _inline_target(text: str, start: int) -> tuple[str, int] | None:
    """Read a destination followed by an optional title and the closing parenthesis."""
    start = _skip_space(text, start)
    target = _destination(text, start)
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


def _destination(text: str, start: int) -> tuple[str, int] | None:
    """Read an angle-delimited target or a bare target with balanced parentheses."""
    index = start
    angled = index < len(text) and text[index] == "<"
    if angled:
        index += 1
        start = index
    depth = 0
    while index < len(text):
        character = text[index]
        if character == "\\" and index + 1 < len(text):
            index += 2
            continue
        if angled:
            if character == ">":
                return _unescape(text[start:index]), index + 1
            if character == "<":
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
    return _unescape(text[start:index]), index


def _skip_space(text: str, index: int) -> int:
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _label(text: str) -> str:
    return " ".join(text.split()).casefold()


def _unescape(text: str) -> str:
    return _ESCAPED_PUNCTUATION.sub(r"\1", text)
