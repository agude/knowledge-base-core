"""Read article-level Markdown footnotes and their citation targets."""

import re
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from markdown_it.tree import SyntaxTreeNode

from kb import dates
from kb.markdown import INLINE_HIDDEN, block_tokens

_LABEL = r"\[\^(?P<label>[^\s\[\]\\]+)\]"
LABEL = re.compile(_LABEL)
_INLINE = re.compile(INLINE_HIDDEN + "|" + _LABEL, re.DOTALL)
_PERSONAL_DATE = re.compile(r"Alex, (\d{4}-\d{2}-\d{2})")


class ContentPaths(Protocol):
    """The content snapshot operations needed to resolve an observation source."""

    def resolve(self, path: str) -> str: ...
    def is_file(self, path: str) -> bool: ...


def is_personal_date(value: str) -> bool:
    """Whether a citation names a valid date supplied by Alex."""
    match = _PERSONAL_DATE.fullmatch(value)
    return match is not None and dates.parse_date(match[1]) is not None


def resolve_observation_path(content: ContentPaths, path: str) -> str | None:
    """Resolve an archived observation path, including a still-pending copy."""
    if not path.startswith("observations/archived/") or not path.endswith(".md"):
        return None
    try:
        resolved = content.resolve(path)
    except (ValueError, RuntimeError):
        return None
    if not resolved.startswith("observations/"):
        return None
    if content.is_file(resolved):
        return resolved
    pending = "observations/pending/" + path.removeprefix("observations/archived/")
    try:
        fallback = content.resolve(pending)
    except (ValueError, RuntimeError):
        return None
    if fallback.startswith("observations/") and content.is_file(fallback):
        return fallback
    return resolved


@dataclass(frozen=True)
class Reference:
    label: str
    line: int
    column: int


@dataclass(frozen=True)
class Observation:
    locator: str
    line: int
    column: int
    end_line: int
    end_column: int


@dataclass(frozen=True)
class Definition:
    label: str
    start: int
    end: int
    references: tuple[Reference, ...]
    observations: tuple[Observation, ...]


@dataclass(frozen=True)
class NestedDefinition:
    label: str
    line: int
    container: str


@dataclass(frozen=True)
class Footnotes:
    references: tuple[Reference, ...]
    definitions: tuple[Definition, ...]
    definition_lines: frozenset[int]
    definition_code_lines: frozenset[int]
    nested_definitions: tuple[NestedDefinition, ...]

    def used_labels(self, start: int, end: int) -> set[str]:
        """Labels cited by the selected prose and by the notes it cites."""
        labels = {ref.label for ref in self.references if start <= ref.line < end}
        pending = list(labels)
        by_label = {definition.label: definition for definition in reversed(self.definitions)}
        while pending:
            definition = by_label.get(pending.pop())
            if definition is None:
                continue
            new = {ref.label for ref in definition.references} - labels
            labels.update(new)
            pending.extend(new)
        return labels

    def cited_lines(self, lines: Sequence[str], start: int, end: int) -> list[str]:
        """Definitions for a selection, in article order."""
        used = self.used_labels(start, end)
        found: list[str] = []
        for definition in self.definitions:
            if definition.label in used:
                if found:
                    found.append("")
                found.extend(lines[definition.start : definition.end])
        return found


def parse(lines: Sequence[str], start: int) -> Footnotes:
    """Find article-level footnotes and map their Markdown blocks to source lines."""
    if not any("[^" in line for line in lines[start:]):
        return Footnotes((), (), frozenset(), frozenset(), ())
    tree = SyntaxTreeNode(block_tokens(lines[start:]))
    references: list[Reference] = []
    definitions: list[Definition] = []
    nested: list[NestedDefinition] = []
    code_lines: set[int] = set()
    source_columns: dict[int, int] = {}
    for node in _blocks(tree):
        if node.type == "inline":
            assert node.map is not None
            refs, _ = _scan(node.content, start + node.map[0], lines, source_columns)
            references.extend(refs)
        elif node.type == "footnote_reference":
            assert node.map is not None
            label = str(node.meta["label"]).casefold()
            first, end = (start + line for line in node.map)
            if node.parent is tree:
                while end > first + 1 and not lines[end - 1].strip():
                    end -= 1
                definition, code = _definition(
                    node, label, first, end, start, lines, source_columns
                )
                definitions.append(definition)
                code_lines.update(code)
            else:
                nested.append(NestedDefinition(label, first, _container(node)))
    occupied = frozenset(
        index for definition in definitions for index in range(definition.start, definition.end)
    )
    return Footnotes(
        tuple(references), tuple(definitions), occupied, frozenset(code_lines), tuple(nested)
    )


def _blocks(tree: SyntaxTreeNode) -> Iterable[SyntaxTreeNode]:
    for node in tree.children:
        yield node
        if node.type != "footnote_reference":
            yield from _blocks(node)


def _container(node: SyntaxTreeNode) -> str:
    parent = node.parent
    while parent is not None:
        if parent.type == "blockquote":
            return "a blockquote"
        parent = parent.parent
    return "a list item"


def _definition(
    node: SyntaxTreeNode,
    label: str,
    first: int,
    end: int,
    offset: int,
    source_lines: Sequence[str],
    source_columns: dict[int, int],
) -> tuple[Definition, set[int]]:
    references: list[Reference] = []
    observations: list[Observation] = []
    code_lines: set[int] = set()
    for child in _blocks(node):
        if child.map is None:
            continue
        child_start, child_end = child.map
        if child.type == "inline":
            refs, locators = _scan(
                child.content, offset + child_start, source_lines, source_columns
            )
            references.extend(refs)
            observations.extend(locators)
        elif child.type in {"code_block", "fence", "html_block"}:
            code_lines.update(range(offset + child_start, offset + child_end))
    return Definition(label, first, end, tuple(references), tuple(observations)), code_lines


def strip_reference_labels(text: str) -> str:
    """Remove footnote references from a line of search prose."""
    return _INLINE.sub(lambda match: " " if match["label"] else match[0], text)


def _scan(
    text: str,
    start: int,
    source_lines: Sequence[str],
    source_columns: dict[int, int],
) -> tuple[tuple[Reference, ...], tuple[Observation, ...]]:
    references: list[Reference] = []
    observations: list[Observation] = []
    newlines = [match.start() for match in re.finditer("\n", text)]
    bases: dict[int, int] = {}

    def source_column(line_offset: int) -> int:
        if line_offset not in bases:
            previous_newline = newlines[line_offset - 1] if line_offset else -1
            content_start = previous_newline + 1
            content_end = newlines[line_offset] if line_offset < len(newlines) else len(text)
            content = text[content_start:content_end]
            line = start + line_offset
            if line < len(source_lines):
                column = source_lines[line].find(content, source_columns.get(line, 0))
                if column < 0:
                    column = source_lines[line].find(content)
            else:
                column = -1
            bases[line_offset] = max(column, 0)
            if column >= 0:
                source_columns[line] = column + len(content)
        return bases[line_offset]

    for match in _INLINE.finditer(text):
        line_offset = bisect_right(newlines, match.start())
        line = start + line_offset
        previous_newline = newlines[line_offset - 1] if line_offset else -1
        column = source_column(line_offset) + match.start() - previous_newline - 1
        if label := match["label"]:
            references.append(Reference(label.casefold(), line, column))
        elif (code := match["code"]) is not None:
            locator = code.replace("\n", " ").strip()
            if locator.startswith("observations/"):
                end_line_offset = bisect_right(newlines, match.end() - 1)
                previous_end_newline = newlines[end_line_offset - 1] if end_line_offset else -1
                end_column = source_column(end_line_offset) + match.end() - previous_end_newline - 1
                observations.append(
                    Observation(
                        locator,
                        line,
                        column,
                        start + end_line_offset,
                        end_column,
                    )
                )
    return tuple(references), tuple(observations)


def rename_labels(notes: Footnotes, raw: list[str], renamed: dict[str, str]) -> list[str]:
    """Rename parsed references and definition labels, preserving hidden examples."""
    if not renamed:
        return raw
    references = {(ref.line, ref.label) for ref in notes.references}
    references.update(
        (ref.line, ref.label) for note in notes.definitions for ref in note.references
    )
    references.update((note.start, note.label) for note in notes.definitions)
    text = "".join(raw)
    newlines = [match.start() for match in re.finditer("\n", text)]

    def rename(match: re.Match[str]) -> str:
        label = (match["label"] or "").casefold()
        line = bisect_right(newlines, match.start())
        if label in renamed and (line, label) in references:
            return f"[^{renamed[label]}]"
        return match[0]

    lines = _INLINE.sub(rename, text).split("\n")
    return [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
