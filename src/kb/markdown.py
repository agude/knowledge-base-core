"""Markdown syntax shared by article and footnote parsing."""

import re
from collections.abc import Sequence
from string import punctuation

from markdown_it import MarkdownIt
from markdown_it.token import Token as Token
from mdit_py_plugins.footnote import footnote_plugin

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
INLINE_HIDDEN = r"\\[^\w\s]|(?P<ticks>`+)(?!`)(?P<code>.*?)(?<!`)(?P=ticks)(?!`)|`+|<!--.*?-->"
_INLINE_HIDDEN = re.compile(INLINE_HIDDEN, re.DOTALL)
_INLINE = MarkdownIt()
_BLOCKS = (
    MarkdownIt()
    .enable("table")
    .use(footnote_plugin, inline=False, move_to_end=False)
    .disable(["normalize", "inline"])
)


def block_tokens(lines: Sequence[str], env: dict[str, object] | None = None) -> list[Token]:
    """Parse blocks in source order, with footnotes and line maps."""
    return _BLOCKS.parse("\n".join(lines) + "\n", env)


def code_block_lines(lines: Sequence[str]) -> frozenset[int]:
    """Return source line indexes covered by fenced or indented code blocks."""
    return frozenset(
        line
        for token in block_tokens(lines)
        if token.type in {"code_block", "fence"} and token.map is not None
        for line in range(*token.map)
    )


def code_span_lines(lines: Sequence[str]) -> frozenset[int]:
    """Return source line indexes covered by inline code spans."""
    text = "\n".join(lines)
    covered: set[int] = set()
    for match in _INLINE_HIDDEN.finditer(text):
        if match["code"] is None:
            continue
        start_line = text.count("\n", 0, match.start())
        end_line = text.count("\n", 0, match.end())
        covered.update(range(start_line, end_line + 1))
    return frozenset(covered)


def inline_text(source: str, env: dict[str, object]) -> str:
    """Visible text from one source line, using the document's reference definitions."""
    tokens = _INLINE.parseInline(source, env)[0]
    return "".join(token.content for token in tokens.children or [] if token.type == "text")


def mask_inline_hidden(text: str) -> str:
    """Blank code spans and HTML comments while preserving line positions."""

    def mask(match: re.Match[str]) -> str:
        if match["code"] is not None or match[0].startswith("<!--"):
            return re.sub(r"[^\n]", " ", match[0])
        return match[0]

    return _INLINE_HIDDEN.sub(mask, text)


def unescaped_span(source: str, text: str, start: int = 0) -> tuple[int, int] | None:
    """Find text in source after Markdown punctuation escapes, returning source offsets."""
    visible: list[str] = []
    offsets: list[int] = []
    index = start
    while index < len(source):
        if source[index] == "\\" and index + 1 < len(source) and source[index + 1] in punctuation:
            visible.append(source[index + 1])
            offsets.append(index + 1)
            index += 2
        else:
            visible.append(source[index])
            offsets.append(index)
            index += 1

    found = "".join(visible).find(text)
    if found < 0 or not text:
        return None
    return offsets[found], offsets[found + len(text) - 1] + 1


def fence_opening(line: str) -> tuple[str, int] | None:
    """The fence character and length when line opens a fence."""
    match = _FENCE.fullmatch(line)
    if match is None:
        return None
    marker, info = match.group(1), match.group(2)
    if marker[0] == "`" and "`" in info:
        return None
    return marker[0], len(marker)


def fence_closes(line: str, marker: str, length: int) -> bool:
    """True when line closes an open fence of this character and length."""
    match = _FENCE.fullmatch(line)
    if match is None:
        return False
    closing, info = match.group(1), match.group(2)
    return closing[0] == marker and len(closing) >= length and not info.strip(" \t")
