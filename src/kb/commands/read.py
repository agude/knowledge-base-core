"""kb read: print the text that each locator names, after a header line."""

import os
import sys
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from pathlib import Path

from kb import args, corpus, locators, names, question
from kb.args import Spec
from kb.context import Context, load
from kb.errors import KbError
from kb.model import Document, Section

WHO = "kb read"
SPEC = Spec(
    usage="read LOCATOR...",
    summary=(
        "Print the text each LOCATOR names with its heading and dates.\n"
        "Use a path, front matter title, or alias, optionally followed by #FRAGMENT.\n"
        "Without a fragment, print the outline and top prose."
    ),
)


def run(words: Sequence[str]) -> int:
    """Run kb read. Output for locators before a failing one is still printed."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if not parsed.words:
        raise SPEC.usage_error()
    context = load(os.environ, sys.platform, Path.home())
    for index, word in enumerate(parsed.words):
        text = render(context, word)
        if index:
            sys.stdout.write("\n")
        sys.stdout.write(text)
    return 0


def render(context: Context, word: str) -> str:
    """The output for one locator. Raises KbError when it names nothing."""
    locator = locators.parse_locator(word)
    relpath = _file(context, locator.path)
    document = corpus.read_document(context.root, relpath)
    disputes = question.disputed_index(context.root) if relpath.startswith("knowledge/") else {}
    if locator.fragment is None:
        return _whole_file(document, relpath, disputes)
    selection = locators.select(document, locator.fragment)
    if selection is None and relpath.startswith("knowledge/"):
        selection = locators.select_heading_slug(document, locator.fragment)
    if selection is None:
        raise KbError(_missing(document, relpath, locator.fragment))
    name = f"{relpath}#{locator.fragment}"
    heading = selection.heading or locators.display_title(document)
    head = _header(document, name, heading, selection.section)
    selected = list(selection.lines)
    if corpus.is_curated(relpath) and selection.start is not None and selection.end is not None:
        selected = locators.cited_disputed_lines(document, selection.start, selection.end, disputes)
    return locators.block(head, selected)


def _file(context: Context, path: str) -> str:
    relpath = corpus.resolve_path(context.root, path, WHO)
    if relpath is None:
        return _named_page(context.root, path)
    if (context.root / relpath).is_dir():
        raise KbError(f"{WHO}: {path} is a directory")
    return relpath


def _named_page(root: Path, name: str) -> str:
    key = names.normalize(name)
    try:
        candidates = list(names.scan(root))
    except (OSError, RuntimeError) as error:
        raise KbError(f"{WHO}: cannot scan page names: {error}") from error
    matches = [candidate for candidate in candidates if key == candidate.key]
    if len(matches) == 1:
        return matches[0].path
    if matches:
        listing = [f'{WHO}: "{name}" matches {len(matches)} pages:']
        listing.extend(f"  {match.text} | {match.path}" for match in matches)
        raise KbError("\n".join(listing))

    listing = [f'{WHO}: no file, title, or alias matches "{name}"']
    if candidates:
        closest = sorted(
            candidates,
            key=lambda candidate: (
                -SequenceMatcher(None, key, candidate.key).ratio(),
                candidate.key,
                candidate.path,
            ),
        )[:5]
        listing.append("Closest titles and aliases:")
        listing.extend(f"  {candidate.text} | {candidate.path}" for candidate in closest)
    raise KbError("\n".join(listing))


def _whole_file(
    document: Document,
    relpath: str,
    disputes: Mapping[str, tuple[str, ...]],
) -> str:
    head = _header(document, relpath, locators.display_title(document), None)
    body = locators.outline(document)
    top = list(document.top_lines())
    if relpath.startswith("knowledge/"):
        source_lines: list[int | None] = [None] if document.title else []
        source_lines.extend(section.start for section in document.sections)
        body = locators.annotate_disputes(document, body, source_lines, disputes, indent=True)
        top = locators.cited_disputed_lines(
            document, document.body_start, document.top_end, disputes
        )
    elif corpus.is_curated(relpath):
        top = list(document.cited_lines(None))
    if body and top:
        body.append("")
    body.extend(top)
    return locators.block(head, body)


def _header(
    document: Document,
    name: str,
    heading: str,
    section: Section | None,
) -> str:
    if not corpus.is_curated(document.path):
        return locators.header(name, heading, None)
    return locators.article_header(document, name, heading, section)


def _missing(document: Document, relpath: str, fragment: str) -> str:
    listing = [f"  {line}" for line in locators.outline(document)]
    return "\n".join([f"{WHO}: {relpath} has no section {fragment}. Its locators:", *listing])
