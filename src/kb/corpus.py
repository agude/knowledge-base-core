"""The content repository's files: finding them, resolving PATH, and reading them.

This module, with config.py, is the code that reads the content repository.
Paths it returns are relative to the repository root, with "/" separators.
"""

import errno
import os
from pathlib import Path

from kb import model
from kb.errors import KbError

CURATED_DIRECTORIES = ("knowledge/", "sources/")
PUBLISHED_AREAS = ("knowledge", "sources", "questions")


def is_curated(relpath: str) -> bool:
    """True for files that recall searches by default: knowledge/ and sources/."""
    return relpath.startswith(CURATED_DIRECTORIES)


def markdown_files(root: Path, under: str) -> list[str]:
    """The Markdown files under a directory, or the file itself, sorted.

    Hidden entries and symlinks are skipped.
    """
    base = root / relative_path(root, under)
    if has_symlink(root, base):
        return []
    if base.is_file():
        found = [base] if base.name.endswith(".md") else []
    else:
        found = []
        for directory, subdirs, names in os.walk(base):
            subdirs[:] = sorted(name for name in subdirs if not name.startswith("."))
            found.extend(
                Path(directory, name)
                for name in names
                if name.endswith(".md") and not name.startswith(".")
            )
    return sorted(
        path.relative_to(root).as_posix()
        for path in found
        if not path.is_symlink() and path.is_file()
    )


def relative_path(root: Path, path: str) -> str:
    """Normalize a path within the repository without dereferencing it."""
    absolute_root = root.absolute()
    return Path(os.path.normpath(absolute_root / path)).relative_to(absolute_root).as_posix()


def has_symlink(root: Path, path: Path) -> bool:
    """Check each component below the root before accessing its children."""
    current = root
    for part in path.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            return True
    return False


def resolve_path(root: Path, path: str, who: str) -> str | None:
    """The content-relative path that PATH names, or None when nothing does.

    PATH is tried as a content-relative path, then relative to knowledge/,
    then as a file name that is unique in the repository. Raises KbError when
    PATH resolves outside the repository, or when a file name matches several
    files. Symlinks are skipped.
    """
    if not path:
        return None
    for candidate in (path, f"knowledge/{path}"):
        try:
            relative = relative_path(root, candidate)
        except ValueError as error:
            if (root / candidate).exists():
                raise KbError(f"{who}: {path} resolves outside the content repository") from error
            continue
        target = root / relative
        if not has_symlink(root, target) and target.exists():
            return relative
    if "/" in path:
        return None
    matches = [
        relpath for relpath in markdown_files(root, ".") if relpath.rsplit("/", 1)[-1] == path
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ambiguous_path_error(path, matches, who)
    return None


def ambiguous_path_error(path: str, matches: list[str], who: str) -> KbError:
    """Build the shared diagnostic for a basename that names several files."""
    ordered = sorted(matches)
    listing = [f'{who}: "{path}" matches {len(ordered)} files:']
    listing.extend(f"  {relpath}" for relpath in ordered)
    return KbError("\n".join(listing))


BOM = "\ufeff"


def strip_bom(text: str) -> str:
    """The text without one leading byte order mark."""
    return text.removeprefix(BOM)


def split_bom(text: str) -> tuple[str, str]:
    """The leading byte order mark, or "", and the rest of the text."""
    return (BOM, text[1:]) if text.startswith(BOM) else ("", text)


def decode_text(data: bytes) -> str:
    """The text of a file's bytes: UTF-8 with a leading byte-order mark removed.

    Bad bytes become U+FFFD, so every file decodes.
    """
    return strip_bom(data.decode("utf-8", errors="replace"))


def read_document(root: Path, relpath: str) -> model.Document:
    """Parse one file. Bytes are decoded as UTF-8, and bad bytes become U+FFFD."""
    try:
        data = read_bytes(root, relpath)
    except OSError as error:
        raise KbError(f"kb: cannot read {relpath}: {error.strerror}") from error
    return model.parse(relpath, decode_text(data))


def read_bytes(root: Path, relpath: str) -> bytes:
    path = root / relative_path(root, relpath)
    if has_symlink(root, path):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), relpath)
    return path.read_bytes()


class Documents:
    """The parsed documents of one content root, each file parsed at most once.

    A command shares one Documents between its cache loads and its excerpts, so a file
    that several blocks print is parsed once.
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        self._parsed: dict[str, model.Document] = {}

    def read(self, relpath: str) -> model.Document:
        """The document at relpath, read from the repository on first use."""
        if relpath not in self._parsed:
            self._parsed[relpath] = read_document(self._root, relpath)
        return self._parsed[relpath]

    def parse(self, relpath: str, text: str) -> model.Document:
        """The document at relpath, parsed from text on first use. text is the file's content."""
        if relpath not in self._parsed:
            self._parsed[relpath] = model.parse(relpath, text)
        return self._parsed[relpath]
