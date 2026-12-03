"""Plan changes to section placement and rewrite links before writing a page batch."""

import os
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from urllib.parse import quote

from kb import articles, corpus, footnotes, links, locators, model, names, snapshot
from kb.errors import KbError


@dataclass(frozen=True)
class _Line:
    text: str
    origin: int | None = None


@dataclass(frozen=True)
class _Block:
    document: model.Document
    lines: list[_Line]


@dataclass(frozen=True)
class _Layout:
    blocks: tuple[_Block, ...]

    def text(self) -> str:
        return "".join(line.text for block in self.blocks for line in block.lines)

    def placements(self, path: str) -> dict[int, int]:
        return {
            line.origin: index
            for index, (block, line) in enumerate(
                (block, line) for block in self.blocks for line in block.lines
            )
            if block.document.path == path and line.origin is not None
        }


@dataclass(frozen=True)
class Restructure:
    """The resulting pages and the old heading that now names the extracted page."""

    source: model.Document
    layouts: dict[str, _Layout]
    extracted_root: int | None = None
    merged_lead: int | None = None

    def question_target_map(self) -> dict[str, dict[str, str]]:
        """Map moved page and heading targets to their new content-relative locators."""
        result: dict[str, dict[str, str]] = {}
        for old_path, fragments in self._retargeted_headings.items():
            for old_fragment, destination in fragments.items():
                if old_fragment is None:
                    result.setdefault(old_path, {})[""] = str(destination)
                    continue
                fragment = destination.fragment
                if fragment is None:
                    layout = self.layouts[destination.path]
                    document = model.parse(destination.path, layout.text())
                    if not document.h1_positions:
                        continue
                    fragment = locators.heading_anchors(document).get(document.h1_positions[0])
                result.setdefault(old_path, {})[old_fragment] = str(
                    locators.Locator(destination.path, fragment)
                )
        return result

    def rewrite_question(
        self, content: snapshot.Worktree, document: model.Document, text: str
    ) -> str:
        return _rewrite(
            content, document.path, _unchanged_layout(document, text), self._retargeted_headings
        )

    def edits(self, root: Path) -> list[tuple[str, str]]:
        """Return changed page texts, including all rewritten inbound links."""
        content = snapshot.Worktree(root)
        moved_targets = self._retargeted_headings
        result = []
        for path in sorted(set(content.markdown_files()) | self.layouts.keys()):
            if not articles.is_page_path(path):
                continue
            if path == self.source.path and path not in self.layouts:
                continue
            if layout := self.layouts.get(path):
                extracted_anchor = None
                if self.extracted_root is not None and path != self.source.path:
                    document = model.parse(path, layout.text())
                    anchors = locators.heading_anchors(document)
                    extracted_anchor = anchors.get(document.h1_positions[0])
                text = _rewrite(content, path, layout, moved_targets, extracted_anchor)
                result.append((path, text))
            else:
                original = corpus.decode_text(content.read_bytes(path))
                document = model.parse(path, original)
                layout = _unchanged_layout(document, original)
                text = _rewrite(content, path, layout, moved_targets)
                if text != original:
                    result.append((path, text))
        return result

    @cached_property
    def _retargeted_headings(self) -> dict[str, dict[str | None, locators.Locator]]:
        documents = {
            block.document.path: block.document
            for layout in self.layouts.values()
            for block in layout.blocks
        }
        documents[self.source.path] = self.source
        targets: dict[str, dict[str | None, locators.Locator]] = {}
        for new_path, layout in self.layouts.items():
            anchors = locators.heading_anchors(model.parse(new_path, layout.text()))
            for old_path, original in documents.items():
                placements = layout.placements(old_path)
                if not placements:
                    continue
                mapped = targets.setdefault(old_path, {})
                original_anchors = locators.heading_anchors(original)
                for fragment, line in _heading_names(original).items():
                    if old_path == self.source.path and line == self.extracted_root:
                        continue
                    if line not in placements:
                        continue
                    anchor = anchors.get(placements[line])
                    if new_path == old_path and anchor == original_anchors.get(line):
                        continue
                    mapped[fragment] = locators.Locator(new_path, anchor)
        if self.extracted_root is not None:
            extracted = next(path for path in self.layouts if path != self.source.path)
            mapped = targets.setdefault(self.source.path, {})
            for fragment, line in _heading_names(self.source).items():
                if line == self.extracted_root:
                    mapped[fragment] = locators.Locator(extracted, None)
        if self.source.path not in self.layouts:
            into, layout = next(iter(self.layouts.items()))
            placements = layout.placements(self.source.path)
            anchors = locators.heading_anchors(model.parse(into, layout.text()))
            lead_anchor = None
            if self.merged_lead is not None:
                lead_anchor = anchors.get(placements[self.merged_lead])
            page = locators.Locator(into, lead_anchor)
            mapped = targets.setdefault(self.source.path, {})
            mapped[None] = page
            for fragment in _heading_names(self.source):
                mapped.setdefault(fragment, page)
            for fragment in ("top", "title"):
                if locators.select(self.source, fragment) is not None:
                    mapped.setdefault(fragment, page)
        return targets


def _unchanged_layout(document: model.Document, text: str) -> _Layout:
    lines = model.split_raw_lines(text)
    return _Layout((_Block(document, _raw_lines(lines, 0, len(lines))),))


def extraction_lead(source: str, destination: str) -> str:
    """Link to the source page from the extracted page's lead."""
    link = _relative(locators.Locator(source, None), destination)
    return f"Extracted from the [source page]({link})."


def extract(
    source: model.Document,
    text: str,
    section: model.Section,
    template: model.Document,
    summary: str,
) -> Restructure:
    """Split a section and its cited notes into a template and leave a linked summary."""
    _require_footnote_sources(source, section)
    ending = _line_ending(text)
    original = model.split_raw_lines(text)
    end = section.end
    notes = source.footnotes
    remaining = _prose_block(source, original, 0, section.start + 1)
    later = _prose_block(source, original, end, len(original))
    link = _relative(locators.Locator(template.path, None), source.path)
    replacement = _literal(source, f"{summary}\n\n[Read more]({link})\n")
    definitions = [
        _prose_block(source, original, span.start, span.end)
        for span in links.reference_definition_spans(source)
        if section.start <= span.start < end
    ]
    kept = (remaining, replacement, *definitions, later)
    remaining_prose = _join(ending, *kept).text()
    summary_notes = model.parse(source.path, remaining_prose).footnotes
    kept_labels = _used_labels(source, remaining_prose, summary_notes)
    previously_used = notes.used_labels(source.body_start, len(source.lines))
    kept_labels.update(
        note.label for note in notes.definitions if note.label not in previously_used
    )

    kept_labels.difference_update(note.label for note in summary_notes.definitions)

    moved_document, moved_raw = _prepare_extracted(source, text, section, template)
    moved = _prose_block(moved_document, moved_raw, section.start + 1, end, shift=1 - section.level)
    moved_notes = moved_document.footnotes.used_labels(section.start + 1, end)
    template_lines = [f"{line}\n" for line in template.lines]
    related = template.sections[-1]
    lead = _Block(template, _raw_lines(template_lines, 0, related.start))
    footer = _Block(template, _raw_lines(template_lines, related.start, len(template_lines)))
    if section.heading == "Related":
        footer = _Block(template, [])
    layouts = {
        source.path: _join(ending, *kept, _notes(source, original, kept_labels)),
        template.path: _join(
            ending, lead, moved, footer, _notes(moved_document, moved_raw, moved_notes)
        ),
    }
    return Restructure(source, layouts, extracted_root=section.start)


def _prepare_extracted(
    source: model.Document, text: str, section: model.Section, template: model.Document
) -> tuple[model.Document, list[str]]:
    notes = source.footnotes
    moved_lines = set(range(section.start + 1, section.end)) - notes.definition_lines
    cited = notes.used_labels(section.start + 1, section.end)
    for note in notes.definitions:
        if note.label in cited:
            moved_lines.update(range(note.start, note.end))
    text = links.inline_reference_links(source, text, moved_lines=moved_lines)
    prepared = model.parse(source.path, text)
    raw = _rename_notes(prepared, template, model.split_raw_lines(text))
    return model.parse(source.path, "".join(raw)), raw


def _require_footnote_sources(
    document: model.Document, section: model.Section | None = None
) -> None:
    source_markers = (
        comment for comment in document.metadata_comments if "sources" in comment.fields
    )
    if (
        "sources" in document.front
        or document.items("sources", section)
        or any(
            section is None or section.start <= comment.span.start < section.end
            for comment in source_markers
        )
    ):
        raise KbError(f"{document.path}: convert legacy sources to footnotes first")


def merge(
    source: model.Document,
    source_text: str,
    target: model.Document,
    target_text: str,
    under: model.Section | None,
) -> Restructure:
    """Insert source prose and footnotes while retaining the target's title."""
    _require_footnote_sources(source)
    last_h2 = next((item for item in reversed(target.sections) if item.level == 2), None)
    insertion = len(target.lines)
    if under is not None:
        insertion = under.end
    elif last_h2 is not None and last_h2.heading == "Related":
        insertion = last_h2.start
    source_text = links.inline_reference_links(source, source_text)
    prepared = model.parse(source.path, source_text)
    source_raw = model.split_raw_lines(source_text)
    target_raw = model.split_raw_lines(target_text)
    shift = under.level - 1 if under is not None else 0
    source_raw = _rename_notes(prepared, target, source_raw)
    renamed_source = model.parse(source.path, "".join(source_raw))
    lead = _prose_block(
        renamed_source, source_raw, source.body_start, source.top_end, shift=1 + shift
    )
    # The source H1 becomes the heading of its lead if the lead has prose.
    if not any(line.text.strip() and line.origin not in source.h1_positions for line in lead.lines):
        lead = _Block(source, [])
    lead_heading = next(
        (line.origin for line in lead.lines if line.origin in source.h1_positions), None
    )
    moved = _prose_block(
        renamed_source,
        source_raw,
        source.top_end,
        len(source_raw),
        shift=shift + (lead_heading is not None),
    )
    layout = _join(
        _line_ending(target_text),
        _prose_block(target, target_raw, 0, insertion),
        lead,
        moved,
        _prose_block(target, target_raw, insertion, len(target_raw)),
        _notes(target, target_raw),
        _notes(renamed_source, source_raw),
    )
    return Restructure(source, {target.path: layout}, merged_lead=lead_heading)


def merge_aliases(text: str, source: model.Document, target: model.Document) -> str:
    seen = {names.normalize(target.title or "")}
    aliases = []
    for value in (
        *target.items("aliases"),
        locators.display_title(source),
        *source.items("aliases"),
    ):
        key = names.normalize(value)
        if key not in seen:
            aliases.append(value)
            seen.add(key)
    return model.edit_front_matter_list(text, "aliases", tuple(aliases))


def _raw_lines(raw: list[str], start: int, end: int) -> list[_Line]:
    return [_Line(raw[index], index) for index in range(start, end)]


def _prose_block(
    document: model.Document, raw: list[str], start: int, end: int, *, shift: int = 0
) -> _Block:
    notes = document.footnotes.definition_lines
    lines = []
    for index in range(start, end):
        if index in notes:
            continue
        line = raw[index]
        if (
            shift
            and index not in document.fenced_lines
            and (heading := model.heading(document.lines[index]))
        ):
            level = heading[0] + shift
            if level > 6:
                raise KbError(f"cannot nest heading {heading[1]!r} below H6")
            line = "#" * level + line[heading[0] :]
        lines.append(_Line(line, index))
    return _Block(document, lines)


def _literal(document: model.Document, text: str) -> _Block:
    return _Block(document, [_Line(line) for line in model.split_raw_lines(text)])


def _line_ending(text: str) -> str:
    return "\r\n" if text.partition("\n")[0].endswith("\r") else "\n"


def _join(ending: str, *blocks: _Block) -> _Layout:
    """Join prose and definition blocks with a blank line between them."""
    result: list[_Block] = []
    for block in blocks:
        lines = block.lines[:]
        while lines and not lines[-1].text.strip():
            lines.pop()
        first = next((i for i, line in enumerate(lines) if line.text.strip()), len(lines))
        if not lines:
            continue
        lines = [
            _Line(line.text.removesuffix("\n").removesuffix("\r") + ending, line.origin)
            for line in lines[first:]
        ]
        if result:
            lines.insert(0, _Line(ending))
        result.append(_Block(block.document, lines))
    return _Layout(tuple(result))


def _notes(document: model.Document, raw: list[str], labels: set[str] | None = None) -> _Block:
    lines: list[_Line] = []
    for note in document.footnotes.definitions:
        if labels is None or note.label in labels:
            if lines:
                lines.append(_Line("\n"))
            lines.extend(_raw_lines(raw, note.start, note.end))
    return _Block(document, lines)


def _used_labels(source: model.Document, prose: str, parsed: footnotes.Footnotes) -> set[str]:
    combined = replace(parsed, definitions=(*parsed.definitions, *source.footnotes.definitions))
    return combined.used_labels(0, len(model.split_lines(prose)))


def _rename_notes(source: model.Document, target: model.Document, raw: list[str]) -> list[str]:
    foreign = _labels(target)
    used = foreign | _labels(source)
    renamed: dict[str, str] = {}
    for note in source.footnotes.definitions:
        if note.label not in foreign or note.label in renamed:
            continue
        suffix = 2
        while f"{note.label}-{suffix}" in used:
            suffix += 1
        label = f"{note.label}-{suffix}"
        used.add(label)
        renamed[note.label] = label
    return footnotes.rename_labels(source.footnotes, raw, renamed)


def _labels(document: model.Document) -> set[str]:
    notes = document.footnotes
    return (
        {ref.label for ref in notes.references}
        | {note.label for note in notes.definitions}
        | {ref.label for note in notes.definitions for ref in note.references}
    )


def _heading_names(document: model.Document) -> dict[str, int]:
    anchors = {anchor: line for line, anchor in locators.heading_anchors(document).items()}
    for section in document.sections:
        anchors.setdefault(section.heading, section.start)
        if slug := locators.legacy_heading_slug(section.heading):
            anchors.setdefault(slug, section.start)
        anchors.setdefault(section.key, section.start)
    return anchors


def _relative(target: locators.Locator, path: str, query: str = "") -> str:
    fragment = "#" + quote(target.fragment, safe="") if target.fragment else ""
    if target.path == path and (query or fragment):
        return query + fragment
    relative = Path(os.path.relpath(target.path, Path(path).parent)).as_posix()
    return quote(relative, safe="/") + query + fragment


def _rewrite(
    content: snapshot.Worktree,
    path: str,
    layout: _Layout,
    targets: dict[str, dict[str | None, locators.Locator]],
    extracted_anchor: str | None = None,
) -> str:
    changes: dict[int, dict[tuple[int, int], str]] = defaultdict(dict)
    lines = model.split_raw_lines(layout.text())
    for origin in {block.document.path: block.document for block in layout.blocks}.values():
        placements = layout.placements(origin.path)
        for reference in links.references(origin):
            span = reference.span
            if reference.line - 1 not in placements or span.line not in placements:
                continue
            replacement = _destination(content, origin, path, reference, targets, extracted_anchor)
            if replacement is not None:
                index = placements[span.line]
                original = origin.lines[span.line]
                offset = _heading_prefix(lines[index]) - _heading_prefix(original)
                changes[index][(span.start + offset, span.end + offset)] = replacement
    for line, edits in changes.items():
        for (start, end), replacement in sorted(edits.items(), reverse=True):
            lines[line] = lines[line][:start] + replacement + lines[line][end:]
    return "".join(lines)


def _heading_prefix(line: str) -> int:
    return len(line) - len(line.lstrip("#"))


def _destination(
    content: snapshot.Worktree,
    origin: model.Document,
    path: str,
    reference: links.Reference,
    targets: dict[str, dict[str | None, locators.Locator]],
    extracted_anchor: str | None,
) -> str | None:
    local = reference.local_target(decode_percent_escapes=True)
    if local is None:
        return None
    try:
        resolved = content.resolve(local.path)
    except (ValueError, RuntimeError):
        return None
    fragments = targets.get(resolved, {})
    fragment = local.fragment
    mapped = fragments.get(fragment)
    if mapped is None and fragment is not None:
        if locators.NUMBERED.fullmatch(fragment):
            fragment = locators.parse_locator(f"#{fragment}").fragment or fragment
        mapped = fragments.get(locators.lower_heading(fragment))
    span = reference.span
    destination_path, suffix = links.split_destination(
        origin.lines[span.line][span.start : span.end]
    )
    query = suffix.partition("#")[0]
    if mapped is None and (page := fragments.get(None)) is not None:
        if page.path == path and suffix:
            return suffix
        return _relative(locators.Locator(page.path, None), path) + suffix
    if mapped is not None and (mapped.path != resolved or mapped.fragment != local.fragment):
        if mapped.path == path and mapped.fragment is None and extracted_anchor is not None:
            return query + "#" + quote(extracted_anchor, safe="")
        return _relative(mapped, path, query)
    if path != origin.path and (
        Path(path).parent != Path(origin.path).parent or not destination_path
    ):
        return _relative(locators.Locator(resolved, local.fragment), path, query)
    return None


def find_section(document: model.Document, fragment: str) -> model.Section:
    """Resolve a numbered section, an exact heading, or a unique heading slug."""
    normalized = locators.parse_locator(f"#{fragment}").fragment or fragment
    if numbered := document.section(normalized):
        return numbered
    exact = [section for section in document.sections if section.heading == fragment]
    if len(exact) > 1:
        raise KbError(f"ambiguous heading {fragment!r} in {document.path}; use a section number")
    if exact:
        return exact[0]
    headings = _heading_names(document)
    line = headings.get(normalized, headings.get(locators.lower_heading(normalized)))
    for section in document.sections:
        if section.start == line:
            return section
    raise KbError(f"no section {fragment!r} in {document.path}")
