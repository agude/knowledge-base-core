"""Read article-level Markdown footnotes and their citation targets."""

import re
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from kb.markdown import fence_closes, fence_opening

_LABEL = r"\[\^(?P<label>[^\s\[\]\\]+)\]"
_DEFINITION = re.compile(r" {0,3}" + _LABEL + r":[ \t]*(?P<body>.*)")
_INDENT = re.compile(r" {0,3}\t| {4}")
_INLINE = re.compile(
    r"\\[^\w\s]|(?P<ticks>`+)(?!`)(?P<code>.*?)(?<!`)(?P=ticks)(?!`)|`+|" + _LABEL,
    re.DOTALL,
)


@dataclass(frozen=True)
class Reference:
    label: str
    line: int


@dataclass(frozen=True)
class Observation:
    locator: str
    line: int


@dataclass(frozen=True)
class Definition:
    label: str
    start: int
    end: int
    references: tuple[Reference, ...]
    observations: tuple[Observation, ...]


@dataclass(frozen=True)
class Footnotes:
    references: tuple[Reference, ...]
    definitions: tuple[Definition, ...]
    definition_lines: frozenset[int]
    definition_code_lines: frozenset[int]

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


def parse(lines: Sequence[str], start: int, skipped: frozenset[int]) -> Footnotes:
    """Find definitions, their inline targets, and references outside code."""
    if not any("[^" in line for line in lines[start:]):
        return Footnotes((), (), frozenset(), frozenset())
    visible = [
        "" if index < start or index in skipped else line for index, line in enumerate(lines)
    ]
    _mask_blocks(visible)
    protected = {
        index
        for match, first, last in _inline_matches(visible)
        if match["code"] is not None
        for index in range(first + 1, last + 1)
    }
    definitions: list[Definition] = []
    code_lines: set[int] = set()
    prose = [""] * len(lines)
    index = start
    while index < len(lines):
        if not visible[index]:
            index += 1
            continue
        line = visible[index]
        match = None if index in protected else _DEFINITION.fullmatch(line)
        if match is None:
            prose[index] = line
            index += 1
            continue

        end = _definition_end(lines, index + 1, skipped)
        body = [match["body"], *(_INDENT.sub("", line, count=1) for line in lines[index + 1 : end])]
        code_lines.update(index + offset for offset in _mask_blocks(body))
        references, observations = _scan(body, index)
        definitions.append(
            Definition(match["label"].casefold(), index, end, references, observations)
        )
        index = end

    references, _ = _scan(prose, 0)
    occupied = frozenset(
        index for definition in definitions for index in range(definition.start, definition.end)
    )
    return Footnotes(references, tuple(definitions), occupied, frozenset(code_lines))


def _definition_end(lines: Sequence[str], start: int, skipped: frozenset[int]) -> int:
    """Indented continuation lines, with any blank lines between them."""
    end = start
    for index in range(start, len(lines)):
        if index in skipped:
            break
        if not lines[index].strip():
            continue
        if not _INDENT.match(lines[index]):
            break
        end = index + 1
    return end


def _mask_blocks(lines: list[str]) -> set[int]:
    """Blank fenced and indented code blocks, retaining their line indexes."""
    fence = None
    code_lines: set[int] = set()
    for index, line in enumerate(lines):
        if fence is not None:
            if fence_closes(line, *fence):
                fence = None
        else:
            fence = fence_opening(line)
            if fence is None and (
                not _INDENT.match(line) or (index > 0 and lines[index - 1].strip())
            ):
                continue
        lines[index] = ""
        code_lines.add(index)
    return code_lines


def _paragraphs(lines: Sequence[str]) -> Iterable[tuple[int, list[str]]]:
    """Runs of nonblank lines in which an inline code span can cross a newline."""
    paragraph: list[str] = []
    for index, line in enumerate(lines):
        if line.strip():
            paragraph.append(line)
        elif paragraph:
            yield index - len(paragraph), paragraph
            paragraph = []
    if paragraph:
        yield len(lines) - len(paragraph), paragraph


def _scan(
    lines: Sequence[str], start: int
) -> tuple[tuple[Reference, ...], tuple[Observation, ...]]:
    references: list[Reference] = []
    observations: list[Observation] = []
    for match, first, _ in _inline_matches(lines):
        line_index = start + first
        if label := match["label"]:
            references.append(Reference(label.casefold(), line_index))
        elif (code := match["code"]) is not None:
            locator = code.replace("\n", " ").strip()
            if locator.startswith("observations/"):
                observations.append(Observation(locator, line_index))
    return tuple(references), tuple(observations)


def _inline_matches(lines: Sequence[str]) -> Iterable[tuple[re.Match[str], int, int]]:
    """Yield inline tokens with the first and last lines they occupy."""
    for index, paragraph in _paragraphs(lines):
        offsets = [0]
        for line in paragraph:
            offsets.append(offsets[-1] + len(line) + 1)
        for match in _INLINE.finditer("\n".join(paragraph)):
            first = index + bisect_right(offsets, match.start()) - 1
            last = index + bisect_right(offsets, match.end() - 1) - 1
            yield match, first, last
