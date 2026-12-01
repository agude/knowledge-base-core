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
    original: Path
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
    scoped_pages = [*batch.pages, new]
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
            scoped_pages.append(path)

    question_edits = _question_edits(root, old, new)
    scoped_questions = [item.target.relative_to(root).as_posix() for item in question_edits]
    updated = replace(
        batch,
        pages=tuple(dict.fromkeys(scoped_pages)),
        questions=tuple(dict.fromkeys((*batch.questions, *scoped_questions))),
    )
    manifest_edit = Edit(manifest, manifest, curation.render_batch(updated).encode())

    fixed_directory(root, new.rsplit("/", 1)[0], command="mv", create=True)
    temporary = scratch.shared_directory(git_directory, "mv")
    _apply(temporary, [*page_edits, *question_edits, manifest_edit], root / old)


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


def _question_edits(root: Path, old: str, new: str) -> list[Edit]:
    edits: list[Edit] = []
    directory = fixed_directory(root, OPEN_QUESTIONS, command="mv", create=False, optional=True)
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


def _apply(scratch_directory: Path, edits: list[Edit], moved_from: Path) -> None:
    """Stage all replacement bytes and roll back completed edits on write failure."""
    with TemporaryDirectory(prefix="mv-", dir=scratch_directory) as directory:
        temporary = Path(directory)
        prepared = []
        for number, edit in enumerate(edits):
            replacement = temporary / f"new-{number}"
            backup = temporary / f"old-{number}"
            replacement.write_bytes(edit.content)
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
                        raise KbError(f"mv: path already exists: {edit.target}")
                    os.link(replacement, edit.target)
                    rollback.callback(edit.target.unlink)
            moved_from.unlink()
            rollback.pop_all()
