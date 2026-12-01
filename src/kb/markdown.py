"""Markdown fence syntax shared by article and footnote parsing."""

import re

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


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
