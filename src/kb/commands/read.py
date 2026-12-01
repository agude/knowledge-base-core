"""kb read: print the text that each locator names, after a header line."""

import os
import sys
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from pathlib import Path

from kb import args, corpus, locators, model, names, question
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
    lines = selection.lines
    if (
        corpus.is_curated(relpath)
        and locator.fragment != "title"
        and (selection.section is not None or locator.fragment == "top")
    ):
        lines = document.cited_lines(selection.section)
    disputed_slug = _selection_slug(document, locator.fragment, selection)
    disputed = [f"Disputed: {title}" for title in disputes.get(f"{relpath}#{disputed_slug}", ())]
    selected = list(lines)
    if disputed:
        heading_line = next(
            (
                index
                for index, line in enumerate(selected)
                if (parsed := model.heading(line)) is not None and parsed[1] == heading
            ),
            None,
        )
        marker = 0 if heading_line is None else heading_line + 1
        selected[marker:marker] = disputed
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
    top = list(document.cited_lines(None) if corpus.is_curated(relpath) else document.top_lines())
    if relpath.startswith("knowledge/"):
        anchors = locators.heading_anchors(document)
        for section in document.sections:
            slug = anchors.get(section.start)
            if slug is None:
                continue
            disputed = disputes.get(f"{relpath}#{slug}", ())
            if not disputed:
                continue
            marker = next(
                index
                for index, line in enumerate(body)
                if line.rstrip().endswith(f"{relpath}#{section.key} | {section.heading}")
            )
            indent = "    " if section.level == 3 else "  "
            body[marker + 1 : marker + 1] = [f"{indent}Disputed: {title}" for title in disputed]
        if document.h1_positions:
            h1_position = document.h1_positions[0]
            slug = anchors.get(h1_position)
            if slug is not None:
                disputed = disputes.get(f"{relpath}#{slug}", ())
                if disputed:
                    h1 = model.heading(document.lines[h1_position])
                    heading_line = next(
                        (
                            index
                            for index, line in enumerate(top)
                            if (parsed := model.heading(line)) is not None
                            and h1 is not None
                            and parsed[1] == h1[1]
                        ),
                        None,
                    )
                    marker = 0 if heading_line is None else heading_line + 1
                    top[marker:marker] = [f"Disputed: {title}" for title in disputed]
    if body and top:
        body.append("")
    body.extend(top)
    return locators.block(head, body)


def _selection_slug(document: Document, fragment: str, selection: locators.Selection) -> str:
    """The heading slug represented by a read locator or its selected section."""
    if selection.section is not None:
        return locators.section_slugs(document).get(selection.section.key, fragment)
    if fragment == "top" and document.h1_positions:
        return locators.heading_anchors(document).get(document.h1_positions[0], "")
    return fragment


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
