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


def move(
    root: Path,
    git_directory: Path,
    batch: curation.Batch,
    manifest: Path,
    old: str,
    target: Path,
    title: str | None,
) -> str | None:
    """Prepare every content edit and register changed paths with the page batch."""
    new = target.relative_to(root).as_posix()
    index = LinkIndex(root)
    content = snapshot.Worktree(root)
    linking_pages = {link.source.locator.path for link in index.inbound(old)}
    page_edits = []
    note = None
    heading_target_mappings: dict[str, str] = {}
    for path in sorted(linking_pages | {old}):
        original = articles.page_path(root, path, "mv")
        article = articles.read(root, path, "mv")
        document = model.parse(path, article.text)
        moved = path == old
        text = _rewrite_links(content, document, article.text, old, new)
        if moved and title is not None and title != document.title:
            text, note = _rename(text, document, title)
            renamed_document = model.parse(new, text)
            heading_target_mappings.update(_changed_heading_anchors(document, renamed_document))
        if moved or text != article.text:
            page_edits.append(
                Edit(original, target if moved else original, (article.bom + text).encode())
            )
    apply_batch(
        root,
        git_directory,
        batch,
        manifest,
        page_edits,
        "mv",
        removed=old,
        created=new,
        questions=question_edits(
            root,
            old,
            new,
            "mv",
            rewrite_links=True,
            heading_target_mappings=heading_target_mappings,
        ),
    )
    return note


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
    manifest_edit = Edit(manifest, manifest, curation.render_batch(updated).encode())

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
            [*page_edits, *question_changes, manifest_edit],
            root / removed if removed is not None else None,
            make_target_directory,
        )
    except OSError as error:
        detail = error.strerror or str(error)
        path = error.filename2 or error.filename
        location = f" ({path})" if path is not None else ""
        raise KbError(f"{who}: could not apply page edits: {detail}{location}") from error


def _rewrite_links(
    content: snapshot.Worktree, document: model.Document, text: str, old: str, new: str
) -> str:
    source = new if document.path == old else document.path
    source_directory = Path(source).parent
    changes: defaultdict[int, dict[links.DestinationSpan, str]] = defaultdict(dict)
    lines = text.split("\n")
    for reference in links.references(document):
        local = reference.local_target(decode_percent_escapes=True)
        if local is None or not links.split_destination(reference.destination)[0]:
            continue
        try:
            destination = content.resolve(local.path)
        except (ValueError, RuntimeError):
            continue
        if destination == old:
            destination = new
        elif source_directory == Path(document.path).parent:
            continue

        span = reference.span
        _, suffix = links.split_destination(lines[span.line][span.start : span.end])
        relative = Path(os.path.relpath(destination, source_directory)).as_posix()
        changes[span.line][span] = quote(relative, safe="/") + suffix

    for line, edits in changes.items():
        for span in sorted(edits, key=lambda item: item.start, reverse=True):
            lines[line] = lines[line][: span.start] + edits[span] + lines[line][span.end :]
    return "\n".join(lines)


def _rename(text: str, document: model.Document, title: str) -> tuple[str, str | None]:
    aliases = document.items("aliases")
    old_title = document.title
    note = None
    if document.h1 is None:
        note = "Note: the page has no H1 to update."
    elif document.h1 != old_title:
        note = f"Note: kept the H1 {document.h1!r} because it differs from the old title."
    else:
        lines = model.split_raw_lines(text)
        index = document.h1_positions[0]
        line = lines[index]
        ending = line[len(line.rstrip("\r\n")) :]
        heading = f"# {title.strip()}"
        if model.heading(heading) != (1, title.strip()):
            heading += " #"
        lines[index] = heading + ending
        text = "".join(lines)
    if old_title and all(names.normalize(old_title) != names.normalize(alias) for alias in aliases):
        text = model.edit_front_matter_list(text, "aliases", (*aliases, old_title))
    return model.edit_front_matter(text, "title", title, quoted=True), note


def _changed_heading_anchors(before: model.Document, after: model.Document) -> dict[str, str]:
    """Map changed anchors for headings at the same body-relative line."""
    old_anchors = locators.heading_anchors(before)
    new_anchors = locators.heading_anchors(after)
    new_by_body_line = {line - after.body_start: anchor for line, anchor in new_anchors.items()}
    return {
        old_anchor: new_anchor
        for line, old_anchor in old_anchors.items()
        if (new_anchor := new_by_body_line.get(line - before.body_start)) is not None
        and old_anchor != new_anchor
    }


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
    heading_target_mappings: Mapping[str, str] | None = None,
) -> list[Edit]:
    """Update matching contexts, conflict targets, and, for moves, question body links."""
    edits: list[Edit] = []
    content = snapshot.Worktree(root)
    resolver = areas.PathResolver(content)
    parse = model.parse if rewrite_links else model.parse_front_matter
    for path, raw in _open_questions(root, who):
        text = corpus.decode_text(raw)
        document = parse(path, text)
        updated = _rewrite_links(content, document, text, old, new) if rewrite_links else text
        if rewrite_context and resolver.canonical_area(document.scalar("context")) == old:
            updated = model.edit_front_matter(updated, "context", new, quoted=True)
        target_value = document.scalar("target")
        if target_value is not None:
            locator = locators.parse_locator(target_value)
            mapped = (
                None
                if target_mappings is None
                else target_mappings.get(locator.path, {}).get(locator.fragment or "")
            )
            if mapped is not None:
                updated = model.edit_front_matter(updated, "target", mapped, quoted=True)
            elif target_mappings is None and locator.path == old and locator.fragment is not None:
                fragment = (heading_target_mappings or {}).get(locator.fragment, locator.fragment)
                updated = model.edit_front_matter(
                    updated, "target", f"{new}#{fragment}", quoted=True
                )
        if updated != text:
            try:
                bom, _ = corpus.split_bom(raw.decode("utf-8"))
            except UnicodeDecodeError as error:
                raise KbError(f"{who}: {path} is not valid UTF-8: {error.reason}") from error
            target_path = root / path
            edits.append(Edit(target_path, target_path, (bom + updated).encode()))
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
