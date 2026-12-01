"""Read links and text mentions from the current knowledge pages."""

import re
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from kb import corpus, footnotes, links, locators, markdown, model, snapshot
from kb.model import Document


@dataclass(frozen=True)
class Location:
    """An article locator and a one-based line in the source file."""

    locator: locators.Locator
    line: int

    def __str__(self) -> str:
        return f"{self.locator}:{self.line}"


@dataclass(frozen=True)
class Link:
    source: Location
    target: locators.Locator
    destination: str


@dataclass(frozen=True)
class TextMention:
    source: Location
    text: str


class LinkIndex:
    """An in-memory index of knowledge pages in a content snapshot."""

    def __init__(
        self,
        root: Path,
        *,
        content: snapshot.Content | None = None,
        documents: Mapping[str, Document] | None = None,
    ) -> None:
        self._pages: dict[str, Document] = {}
        self._canonical_pages: dict[str, str] = {}
        self._outbound: dict[str, tuple[Link, ...]] = {}
        self._inbound: defaultdict[str, list[Link]] = defaultdict(list)
        content = snapshot.Worktree(root) if content is None else content
        for path in dict.fromkeys(content.markdown_files()):
            if not path.startswith("knowledge/"):
                continue
            document = documents.get(path) if documents is not None else None
            if document is None and documents is not None:
                continue
            try:
                self._canonical_pages[path] = content.resolve(path)
            except (ValueError, OSError, RuntimeError):
                continue
            if document is None:
                document = (
                    corpus.read_document(root, path)
                    if isinstance(content, snapshot.Worktree)
                    else model.parse(path, corpus.decode_text(content.read_bytes(path)))
                )
            self._pages[path] = document
            outgoing = tuple(_outbound(content, document))
            self._outbound[path] = outgoing
            for link in outgoing:
                self._inbound[link.target.path].append(link)

    def has_page(self, path: str) -> bool:
        """Whether the worktree scan included this page."""
        return path in self._pages

    def outbound(self, path: str) -> tuple[Link, ...]:
        """Local links from the page, in source order."""
        return self._outbound.get(path, ())

    def inbound(self, path: str, fragment: str | None = None) -> tuple[Link, ...]:
        """Links to the page at any anchor, or to the specific section named by fragment."""
        incoming = self._inbound.get(path, ())
        if fragment is None:
            return tuple(incoming)
        document = self._pages.get(path)
        keys = _section_keys(document) if document else {}
        section = _section_key(fragment, keys)
        return tuple(
            link
            for link in incoming
            if (anchor := link.target.fragment) is not None
            and _section_key(anchor, keys) == section
        )

    def orphans(self) -> list[str]:
        """Pages with no incoming links from another knowledge page."""
        return [
            path
            for path in self._pages
            if not any(
                self._canonical_pages[link.source.locator.path] != self._canonical_pages[path]
                for link in self.inbound(self._canonical_pages[path])
            )
        ]

    def text_mentions(self, path: str) -> Iterator[TextMention]:
        """Yield one result per line in other pages that names this page."""
        page = self._pages[path]
        names = {name.strip().casefold() for name in (page.title or "", *page.items("aliases"))}
        names.discard("")
        if not names:
            return
        alternatives = "|".join(re.escape(name) for name in sorted(names))
        pattern = re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)")
        for document in self._pages.values():
            if document.path != path:
                for line, text in _prose_lines(document):
                    if pattern.search(text.casefold()):
                        yield TextMention(_location(document, line), text)


def _outbound(content: snapshot.Content, document: Document) -> Iterator[Link]:
    for reference in links.references(document):
        target = reference.local_target(decode_percent_escapes=True)
        if target is None:
            continue
        try:
            path = content.resolve(target.path)
        except (ValueError, RuntimeError):
            continue
        yield Link(
            _location(document, reference.line),
            locators.Locator(path, target.fragment),
            reference.destination,
        )


def _section_keys(document: Document) -> dict[str, str]:
    keys = {slug: key for key, slug in locators.section_slugs(document).items()}
    for section in document.sections:
        keys[section.key] = section.key
        keys.setdefault(section.heading, section.key)
        if legacy_slug := locators.legacy_heading_slug(section.heading):
            keys.setdefault(legacy_slug, section.key)
    return keys


def _section_key(fragment: str, keys: dict[str, str]) -> str:
    normalized = locators.parse_locator(f"#{fragment}").fragment or fragment
    return keys.get(normalized, keys.get(locators.lower_heading(normalized), normalized))


def _location(document: Document, line: int) -> Location:
    index = line - 1
    fragment = None
    if index not in document.footnotes.definition_lines:
        fragment = next(
            (section.key for section in reversed(document.sections) if section.start <= index),
            "top",
        )
    return Location(locators.Locator(document.path, fragment), line)


def _prose_lines(document: Document) -> Iterator[tuple[int, str]]:
    env: dict[str, object] = {}
    for block in markdown.block_tokens(document.lines[document.body_start :], env):
        if block.type != "inline" or block.map is None:
            continue
        first = document.body_start + block.map[0] + 1
        visible = markdown.mask_inline_hidden(block.content)
        for line, source in enumerate(visible.split("\n"), first):
            text = markdown.inline_text(footnotes.strip_reference_labels(source), env).strip()
            if text:
                yield line, text
