"""Prepare and apply a page move and its dependent edits under the write lock."""

import os
import stat
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from kb import areas, articles, corpus, curation, links, model, names, scratch, snapshot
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
) -> None:
    """Prepare every content edit and register changed paths with the page batch."""
    new = target.relative_to(root).as_posix()
    index = LinkIndex(root)
    linking_pages = {link.source.locator.path for link in index.inbound(old)}
    page_edits = []
    for path in sorted(linking_pages | {old}):
        original = articles.page_path(root, path, "mv")
        article = articles.read(root, path, "mv")
        document = model.parse(path, article.text)
        moved = path == old
        text = _rewrite_links(snapshot.Worktree(root), document, article.text, old, new)
        if moved and title is not None and title != document.title:
            text = _rename(text, document, title)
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
        questions=question_edits(root, old, new, "mv"),
    )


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

    if created is not None:
        fixed_directory(root, created.rsplit("/", 1)[0], command=who, create=True)
    temporary = scratch.shared_directory(git_directory, who)
    _apply(
        temporary,
        [*page_edits, *question_changes, manifest_edit],
        root / removed if removed is not None else None,
    )


def _rewrite_links(
    content: snapshot.Worktree, document: model.Document, text: str, old: str, new: str
) -> str:
    source = new if document.path == old else document.path
    source_directory = Path(source).parent
    changes: defaultdict[int, dict[links.DestinationSpan, str]] = defaultdict(dict)
    lines = text.split("\n")
    for reference in links.references(document):
        local = reference.local_target(decode_percent_escapes=True)
        if local is None or not reference.destination.partition("#")[0]:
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
        _, separator, fragment = lines[span.line][span.start : span.end].partition("#")
        relative = Path(os.path.relpath(destination, source_directory)).as_posix()
        changes[span.line][span] = quote(relative, safe="/") + separator + fragment

    for line, edits in changes.items():
        for span in sorted(edits, key=lambda item: item.start, reverse=True):
            lines[line] = lines[line][: span.start] + edits[span] + lines[line][span.end :]
    return "\n".join(lines)


def _rename(text: str, document: model.Document, title: str) -> str:
    aliases = document.items("aliases")
    old_title = document.title
    if old_title and all(names.normalize(old_title) != names.normalize(alias) for alias in aliases):
        text = model.edit_front_matter_list(text, "aliases", (*aliases, old_title))
    return model.edit_front_matter(text, "title", title, quoted=True)


def question_edits(root: Path, old: str, new: str, who: str) -> list[Edit]:
    edits: list[Edit] = []
    directory = fixed_directory(root, OPEN_QUESTIONS, command=who, create=False, optional=True)
    if directory is None:
        return edits
    for path in sorted(set(corpus.markdown_files(root, OPEN_QUESTIONS))):
        if not path.startswith(f"{OPEN_QUESTIONS}/"):
            continue
        target = root / path
        raw = target.read_bytes()
        document = model.parse_front_matter(path, corpus.decode_text(raw))
        if areas.canonical_area(root, document.scalar("context")) == old:
            bom, text = corpus.split_bom(raw.decode("utf-8"))
            updated = model.edit_front_matter(text, "context", new, quoted=True)
            edits.append(Edit(target, target, (bom + updated).encode()))
    return edits


def _apply(scratch_directory: Path, edits: list[Edit], moved_from: Path | None) -> None:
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
