"""Read article-level Markdown footnotes and their citation targets."""

import re
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from mdit_py_plugins.footnote import footnote_plugin

from kb import links

_LABEL = r"\[\^(?P<label>[^\s\[\]\\]+)\]"
_INLINE = re.compile(
    r"\\[^\w\s]|(?P<ticks>`+)(?!`)(?P<code>.*?)(?<!`)(?P=ticks)(?!`)|`+|<!--.*?-->"
    r"|<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>|" + _LABEL,
    re.DOTALL,
)

# An observation locator written as plain prose, outside a code span. A word character,
# slash, or hyphen on either side, or an extension after ".md", means another path.
_BARE_OBSERVATION = re.compile(
    r"(?<![\w/.-])observations/[^\s`<>()\[\];,]+?\.md(?![\w/-]|\.\w)(?:#[^\s`<>()\[\];,]+)?"
)
_TRAILING = ".,;:!?\"'*"

# Keep definitions in source order and use block maps for exact edit spans.
# The model supplies line boundaries. Inline scanning retains token line numbers.
_BLOCKS = (
    MarkdownIt()
    .use(footnote_plugin, inline=False, move_to_end=False)
    .disable(["normalize", "inline"])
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
    # Observation locators in the definition's prose without backticks. Citation checks
    # read only inline code, so these escape validation.
    bare_observations: tuple[Observation, ...] = ()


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
    tree = SyntaxTreeNode(_BLOCKS.parse("\n".join(lines[start:]) + "\n"))
    references: list[Reference] = []
    definitions: list[Definition] = []
    nested: list[NestedDefinition] = []
    code_lines: set[int] = set()
    for node in _blocks(tree):
        if node.type == "inline":
            assert node.map is not None
            refs, _, _ = _scan(node.content, start + node.map[0])
            references.extend(refs)
        elif node.type == "footnote_reference":
            assert node.map is not None
            label = str(node.meta["label"]).casefold()
            first, end = (start + line for line in node.map)
            if node.parent is tree:
                while end > first + 1 and not lines[end - 1].strip():
                    end -= 1
                definition, code = _definition(node, label, first, end, start)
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
    node: SyntaxTreeNode, label: str, first: int, end: int, offset: int
) -> tuple[Definition, set[int]]:
    references: list[Reference] = []
    observations: list[Observation] = []
    bare: list[Observation] = []
    code_lines: set[int] = set()
    for child in _blocks(node):
        if child.map is None:
            continue
        child_start, child_end = child.map
        if child.type == "inline":
            refs, locators, plain = _scan(child.content, offset + child_start)
            references.extend(refs)
            observations.extend(locators)
            bare.extend(plain)
        elif child.type in {"code_block", "fence", "html_block"}:
            code_lines.update(range(offset + child_start, offset + child_end))
    definition = Definition(label, first, end, tuple(references), tuple(observations), tuple(bare))
    return definition, code_lines


def strip_reference_labels(text: str) -> str:
    """Remove footnote references from a line of search prose."""
    return _INLINE.sub(lambda match: " " if match["label"] else match[0], text)


def _blanked(match: re.Match[str]) -> str:
    """Inline markup as spaces of the same length; escapes stay for the link reader."""
    return match[0] if match[0].startswith("\\") else " " * len(match[0])


def _scan(
    text: str, start: int
) -> tuple[tuple[Reference, ...], tuple[Observation, ...], tuple[Observation, ...]]:
    """Footnote references, inline-code observation locators, and bare locators in text."""
    references: list[Reference] = []
    observations: list[Observation] = []
    bare_matches: list[re.Match[str]] = []
    newlines = [match.start() for match in re.finditer("\n", text)]

    def line_of(index: int) -> int:
        return start + bisect_right(newlines, index)

    previous = 0
    for match in _INLINE.finditer(text):
        bare_matches.extend(_BARE_OBSERVATION.finditer(text, previous, match.start()))
        previous = match.end()
        line = line_of(match.start())
        if label := match["label"]:
            references.append(Reference(label.casefold(), line))
        elif (code := match["code"]) is not None:
            locator = code.replace("\n", " ").strip()
            if locator.startswith("observations/"):
                observations.append(Observation(locator, line))
    bare_matches.extend(_BARE_OBSERVATION.finditer(text, previous))
    targets = links.inline_target_spans(_INLINE.sub(_blanked, text)) if bare_matches else []
    bare = [
        Observation(found[0].rstrip(_TRAILING), line_of(found.start()))
        for found in bare_matches
        if not any(start < found.start() < end for start, end in targets)
    ]
    return tuple(references), tuple(observations), tuple(bare)
