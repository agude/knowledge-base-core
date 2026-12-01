"""Read and atomically replace one curated article under the caller's write lock."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from kb import corpus, scratch
from kb.content_paths import fixed_directory
from kb.errors import KbError


@dataclass(frozen=True)
class Article:
    """One article's original bytes, its byte order mark, and its text after the mark."""

    relpath: str
    original: bytes
    bom: str
    text: str


def is_page_path(path: str, directory: str = "knowledge") -> bool:
    """Whether path is a visible, content-relative Markdown path under the selected root."""
    parts = path.split("/")
    return (
        path.startswith(f"{directory}/")
        and path.endswith(".md")
        and not any(character in path for character in "\\:#\r\n\0")
        and all(part and not part.startswith(".") for part in parts)
    )


def page_path(root: Path, path: str, who: str, directory: str = "knowledge") -> Path:
    """Validate a page path without following symlinks."""
    if not is_page_path(path, directory):
        raise KbError(f"{who}: expected a Markdown path under {directory}/: {path}")
    target = root / path
    fixed_directory(root, path.rsplit("/", 1)[0], command=who, create=False, optional=True)
    if target.is_symlink():
        raise KbError(f"{who}: page is a symlink: {path}")
    return target


def create(
    root: Path,
    git_directory: Path,
    relpath: str,
    text: str,
    who: str,
    *,
    directory: str = "knowledge",
) -> None:
    """Publish a new page atomically without replacing an existing file."""
    target = page_path(root, relpath, who, directory)
    temporary = scratch.create_file(
        scratch.shared_directory(git_directory, who),
        f"{who}-",
        ".md",
        text.encode("utf-8"),
        mode=0o666,
    )
    try:
        fixed_directory(root, relpath.rsplit("/", 1)[0], command=who, create=True)
        os.link(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def read(root: Path, relpath: str, who: str) -> Article:
    """Read an article that must be UTF-8."""
    path = root / relpath
    try:
        original = path.read_bytes()
    except OSError as error:
        raise KbError(f"{who}: cannot read {relpath}: {error.strerror}") from error
    try:
        decoded = original.decode("utf-8")
    except UnicodeDecodeError as error:
        raise KbError(f"{who}: {relpath} is not valid UTF-8: {error.reason}") from error
    bom, text = corpus.split_bom(decoded)
    return Article(relpath, original, bom, text)


def write(root: Path, git_directory: Path, article: Article, text: str, who: str) -> bool:
    """Replace the article with text, keeping its mode and byte order mark.

    Returns False and writes nothing when the bytes would not change. The caller holds the
    content repository's write lock, so the file cannot change between read and replace.
    """
    result = (article.bom + text).encode("utf-8")
    if result == article.original:
        return False
    path = root / article.relpath
    temporary = scratch.create_file(
        scratch.shared_directory(git_directory, who),
        f"{who}-",
        ".md",
        result,
        mode=stat.S_IMODE(path.stat().st_mode),
    )
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return True
