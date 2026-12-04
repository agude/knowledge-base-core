"""Prepare and apply a page move and its dependent edits under the write lock."""

import os
import stat
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from kb import areas, articles, corpus, curation, links, locators, model, names, scratch, snapshot
from kb.content_paths import fixed_directory
from kb.errors import KbError
from kb.link_index import LinkIndex

OPEN_QUESTIONS = "questions/open"


@dataclass(frozen=True)
class Edit:
    original: Path | None
    target: Path
    content: bytes


def rewrite_page(
    root: Path,
    git_directory: Path,
    batch: curation.Batch,
    manifest: Path,
    old: str,
    target: Path,
    title: str | None,
) -> tuple[bool, str | None]:
    """Move or retitle a page and preserve what its inbound links refer to."""
    new = target.relative_to(root).as_posix()
    moving = old != new
    who = "mv" if moving else "edit"
    article = articles.read(root, old, who)
    document = model.parse(old, article.text)
    content = snapshot.Worktree(root)
    note = None
    text = article.text
    if title is not None and (not moving or title != document.title):
        text, note = edit_title(text, document, title, keep_alias=moving)
    revised = model.parse(new, text)
    heading_map = _heading_anchor_targets(document, revised)
    page_target_fragments = frozenset(
        fragment
        for fragment in ("title", "top")
        if text != article.text
        and locators.is_legacy_page_target(document, fragment)
        and not locators.is_legacy_page_target(revised, fragment)
    )
    if not moving and not heading_map and not page_target_fragments:
        return articles.write(root, git_directory, article, text, who), note

    original = articles.page_path(root, old, who)
    rewritten = _rewrite_links(content, document, article.text, old, new, heading_map)
    if rewritten != article.text:
        text = rewritten
        if title is not None and (not moving or title != document.title):
            text, _ = edit_title(text, document, title, keep_alias=moving)
    page_edits = [Edit(original, target, (article.bom + text).encode())]
    linking_pages = {link.source.locator.path for link in LinkIndex(root).inbound(old)} - {old}
    for path in sorted(linking_pages):
        backlink = articles.read(root, path, who)
        text = _rewrite_links(
            content, model.parse(path, backlink.text), backlink.text, old, new, heading_map
        )
        if text != backlink.text:
            original = articles.page_path(root, path, who)
            page_edits.append(Edit(original, original, (backlink.bom + text).encode()))
    apply_batch(
        root,
        git_directory,
        batch,
        manifest,
        page_edits,
        who,
        removed=old if moving else None,
        created=new if moving else None,
        questions=question_edits(
            root,
            old,
            new,
            who,
            rewrite_links=True,
            rewrite_context=moving,
            heading_target_mappings=heading_map,
            page_target_fragments=page_target_fragments,
        ),
    )
    return True, note


def apply_batch(
    root: Path,
    git_directory: Path,
    batch: curation.Batch,
    manifest: Path,
    page_edits: list[Edit],
    who: str,
    *,
    removed: str | None = None,
    created: str | None = None,
    questions: list[Edit] | None = None,
) -> None:
    """Register the affected paths and apply the batch's edits as one operation."""
    question_changes = questions or []
    scoped_pages = [created] if created is not None else []
    scoped_pages.extend(item.target.relative_to(root).as_posix() for item in page_edits)
    if removed is not None:
        scoped_pages.append(removed)
    scoped_questions = [item.target.relative_to(root).as_posix() for item in question_changes]
    updated = replace(
        batch,
        pages=tuple(dict.fromkeys((*batch.pages, *scoped_pages))),
        questions=tuple(dict.fromkeys((*batch.questions, *scoped_questions))),
    )
    edits = [*page_edits, *question_changes]
    if batch.pages and updated != batch:
        edits.append(Edit(manifest, manifest, curation.render_batch(updated).encode()))

    def make_target_directory(rollback: ExitStack) -> None:
        def remove_on_failure(directory: Path) -> None:
            rollback.callback(directory.rmdir)

        if created is not None:
            fixed_directory(
                root,
                created.rsplit("/", 1)[0],
                command=who,
                create=True,
                on_create=remove_on_failure,
            )

    try:
        temporary = scratch.shared_directory(git_directory, who)
        _apply(
            temporary,
            edits,
            root / removed if removed is not None else None,
            make_target_directory,
        )
    except OSError as error:
        detail = error.strerror or str(error)
        path = error.filename2 or error.filename
        location = f" ({path})" if path is not None else ""
        raise KbError(f"{who}: could not apply page edits: {detail}{location}") from error


def _rewrite_links(
    content: snapshot.Worktree,
    document: model.Document,
    text: str,
    old: str,
    new: str,
    heading_map: Mapping[str, str | None],
) -> str:
    source = new if document.path == old else document.path
    source_directory = Path(source).parent
    changes: defaultdict[int, dict[links.DestinationSpan, str]] = defaultdict(dict)
    lines = text.split("\n")
    for reference in links.references(document):
        local = reference.local_target(decode_percent_escapes=True)
        if local is None:
            continue
        try:
            destination = content.resolve(local.path)
        except (ValueError, RuntimeError):
            continue
        span = reference.span
        path, suffix = links.split_destination(lines[span.line][span.start : span.end])
        if destination == old and local.fragment is not None:
            anchor = locators.lower_heading(local.fragment)
            if anchor in heading_map:
                fragment = heading_map[anchor]
                suffix = suffix.partition("#")[0]
                if fragment is not None:
                    suffix += "#" + quote(fragment, safe="")
                elif not path and not suffix:
                    path = quote(Path(new).name, safe="")
        if path and (
            (destination == old and old != new) or source_directory != Path(document.path).parent
        ):
            if destination == old:
                destination = new
            relative = Path(os.path.relpath(destination, source_directory)).as_posix()
            path = quote(relative, safe="/")
        if path + suffix != lines[span.line][span.start : span.end]:
            changes[span.line][span] = path + suffix

    for line, edits in changes.items():
        for span in sorted(edits, key=lambda item: item.start, reverse=True):
            lines[line] = lines[line][: span.start] + edits[span] + lines[line][span.end :]
    return "\n".join(lines)


def edit_title(
    text: str, document: model.Document, title: str, *, keep_alias: bool
) -> tuple[str, str | None]:
    old_title = document.title
    note = None
    if document.h1 is None:
        noun = "page" if keep_alias else "article"
        note = f"Note: the {noun} has no H1 to update."
    elif document.h1 != old_title:
        heading = f"H1 {document.h1!r}" if keep_alias else "existing H1"
        note = f"Note: kept the {heading} because it differs from the old title."
    elif document.h1 != title:
        lines = model.split_raw_lines(text)
        index = document.h1_positions[0]
        line = lines[index]
        ending = line[len(line.rstrip("\r\n")) :]
        lines[index] = f"# {heading_text(title)}{ending}"
        text = "".join(lines)
    aliases = document.items("aliases")
    if (
        keep_alias
        and old_title
        and all(names.normalize(old_title) != names.normalize(alias) for alias in aliases)
    ):
        text = model.edit_front_matter_list(text, "aliases", (*aliases, old_title))
    return model.edit_front_matter(text, "title", title, quoted=True), note


def heading_text(title: str) -> str:
    heading = title.strip()
    return heading if model.heading(f"# {heading}") == (1, heading) else heading + " #"


def _heading_anchor_targets(before: model.Document, after: model.Document) -> dict[str, str | None]:
    """Map heading aliases to current GitHub anchors at matching body-relative lines."""
    old_anchors = locators.heading_anchors(before)
    new_anchors = locators.heading_anchors(after)
    new_by_body_line = {line - after.body_start: anchor for line, anchor in new_anchors.items()}
    sections = {section.start: section.key for section in before.sections}
    targets: dict[str, str | None] = {}
    for line, old_anchor in old_anchors.items():
        targets[locators.lower_heading(old_anchor)] = new_by_body_line.get(line - before.body_start)
    for line in old_anchors:
        new_anchor = new_by_body_line.get(line - before.body_start)
        heading = model.heading(before.lines[line])
        if heading is None:
            continue
        aliases = {heading[1], locators.legacy_heading_slug(heading[1])}
        if line in sections:
            aliases.add(sections[line])
        for alias in aliases:
            if alias:
                targets.setdefault(locators.lower_heading(alias), new_anchor)
    for alias in ("title", "top"):
        targets.setdefault(
            alias,
            new_by_body_line.get(before.h1_positions[0] - before.body_start)
            if before.h1_positions
            else None,
        )
    return targets


def questions_with_context(root: Path, page: str, who: str) -> list[str]:
    """List open questions whose stored context resolves to the page."""
    matching = []
    resolver = areas.PathResolver(snapshot.Worktree(root))
    for path, raw in _open_questions(root, who):
        document = model.parse_front_matter(path, corpus.decode_text(raw))
        if resolver.canonical_area(document.scalar("context")) == page:
            matching.append(path)
    return matching


def questions_with_target(root: Path, page: str, who: str) -> list[str]:
    """List open conflict questions with targets in the page being removed."""
    matching = []
    content = snapshot.Worktree(root)
    for path, raw in _open_questions(root, who):
        document = model.parse_front_matter(path, corpus.decode_text(raw))
        target = document.scalar("target")
        if target is None:
            continue
        try:
            resolved = content.resolve(locators.parse_locator(target).path)
        except (ValueError, RuntimeError):
            continue
        if resolved == page:
            matching.append(path)
    return matching


def question_edits(
    root: Path,
    old: str,
    new: str,
    who: str,
    *,
    rewrite_links: bool = False,
    rewrite_context: bool = True,
    target_mappings: Mapping[str, Mapping[str, str]] | None = None,
    heading_target_mappings: Mapping[str, str | None] | None = None,
    page_target_fragments: frozenset[str] = frozenset(),
    rewrite_body: Callable[[snapshot.Worktree, model.Document, str], str] | None = None,
) -> list[Edit]:
    """Update matching contexts, conflict targets, and Markdown body links."""
    edits: list[Edit] = []
    content = snapshot.Worktree(root)
    resolver = areas.PathResolver(content)
    parse = model.parse if rewrite_links or rewrite_body else model.parse_front_matter
    heading_map = heading_target_mappings or {}
    for path, raw in _open_questions(root, who):
        text = corpus.decode_text(raw)
        document = parse(path, text)
        updated = text
        if rewrite_body is not None:
            updated = rewrite_body(content, document, text)
        elif rewrite_links:
            updated = _rewrite_links(content, document, text, old, new, heading_map)
        if rewrite_context and resolver.canonical_area(document.scalar("context")) == old:
            updated = model.edit_front_matter(updated, "context", new, quoted=True)
        target_value = document.scalar("target")
        if target_value is not None:
            locator = locators.parse_locator(target_value)
            try:
                target_path = content.resolve(locator.path)
            except (ValueError, RuntimeError):
                target_path = None
            fragment = locator.fragment
            mapped = None
            if target_mappings is not None and target_path is not None:
                fragments = target_mappings.get(target_path, {})
                fragment_key = fragment or ""
                mapped = fragments.get(
                    fragment_key, fragments.get(locators.lower_heading(fragment_key))
                )
            elif target_path == old:
                new_fragment = None
                if fragment is not None and fragment not in page_target_fragments:
                    new_fragment = heading_map.get(locators.lower_heading(fragment), fragment)
                if new != old or new_fragment != fragment:
                    mapped = str(locators.Locator(new, new_fragment))
            if mapped is not None and mapped != target_value:
                updated = model.edit_front_matter(updated, "target", mapped, quoted=True)
        if updated != text:
            try:
                bom, _ = corpus.split_bom(raw.decode("utf-8"))
            except UnicodeDecodeError as error:
                raise KbError(f"{who}: {path} is not valid UTF-8: {error.reason}") from error
            question_path = root / path
            edits.append(Edit(question_path, question_path, (bom + updated).encode()))
    return edits


def _open_questions(root: Path, who: str) -> Iterator[tuple[str, bytes]]:
    directory = fixed_directory(root, OPEN_QUESTIONS, command=who, create=False, optional=True)
    if directory is None:
        return
    for path in sorted(set(corpus.markdown_files(root, OPEN_QUESTIONS))):
        if not path.startswith(f"{OPEN_QUESTIONS}/"):
            continue
        yield path, (root / path).read_bytes()


def _apply(
    scratch_directory: Path,
    edits: list[Edit],
    moved_from: Path | None,
    make_target_directory: Callable[[ExitStack], None] | None = None,
) -> None:
    """Stage all replacement bytes and roll back completed edits on write failure."""
    with TemporaryDirectory(prefix="page-edit-", dir=scratch_directory) as directory:
        temporary = Path(directory)
        prepared = []
        for number, edit in enumerate(edits):
            replacement = temporary / f"new-{number}"
            backup = temporary / f"old-{number}"
            replacement.write_bytes(edit.content)
            if edit.original is not None:
                replacement.chmod(stat.S_IMODE(edit.original.stat().st_mode))
            if edit.original == edit.target:
                os.link(edit.original, backup)
            prepared.append((edit, replacement, backup))

        with ExitStack() as rollback:
            if make_target_directory is not None:
                make_target_directory(rollback)
            for edit, replacement, backup in prepared:
                if edit.original == edit.target:
                    replacement.replace(edit.target)
                    rollback.callback(backup.replace, edit.target)
                else:
                    if edit.target.exists() or edit.target.is_symlink():
                        raise KbError(f"path already exists: {edit.target}")
                    os.link(replacement, edit.target)
                    rollback.callback(edit.target.unlink)
            if moved_from is not None:
                moved_from.unlink()
            rollback.pop_all()
