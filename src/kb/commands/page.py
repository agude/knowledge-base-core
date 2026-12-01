"""Create, move, remove, and edit page metadata inside curation batches."""

import os
import sys
from collections.abc import Callable, Sequence
from importlib.resources import files
from pathlib import Path

from kb import (
    args,
    articles,
    corpus,
    curation,
    dates,
    git,
    lint,
    lock,
    model,
    names,
    page_move,
    page_structure,
    scratch,
    secrets,
    sections,
)
from kb.args import Spec
from kb.commands import curate
from kb.context import load
from kb.errors import KbError
from kb.link_index import LinkIndex
from kb.locators import parse_locator

NEW_SPEC = Spec(
    usage="new PATH --template NAME --title TITLE [--alias A]...",
    summary="Create a page from the page or project template in an open curation batch.",
    valued=frozenset({"--template", "--title"}),
    repeated=frozenset({"--alias"}),
)
META_SPEC = Spec(
    usage="edit meta ARTICLE KEY [VALUE... | --unset | --add ALIAS | --remove ALIAS]",
    summary=(
        "Set the front-matter title or replace the alias list. Use --add or --remove "
        "with one alias. Use --unset for ttl, verified, or sources. "
        "A title edit also updates a matching H1. "
        "Requires an open curation batch."
    ),
    switches=frozenset({"--unset", "--add", "--remove"}),
)
MV_SPEC = Spec(
    usage="mv OLD NEW [--title NEW_TITLE]",
    summary="Move a page and update links and open questions in a page batch.",
    valued=frozenset({"--title"}),
)
RM_SPEC = Spec(
    usage="rm PATH",
    summary="Remove a page with no links from other pages or open question contexts.",
)
EXTRACT_SPEC = Spec(
    usage="edit extract ARTICLE#SECTION --to PATH [--title T] [--summary TEXT]",
    summary="Extract a section and leave a linked summary in the original page.",
    valued=frozenset({"--to", "--title", "--summary"}),
)
MERGE_SPEC = Spec(
    usage="edit merge FROM INTO [--under HEADING]",
    summary="Merge two pages and update inbound links and open question contexts.",
    valued=frozenset({"--under"}),
)
TEMPLATES = ("page", "project")
UNSET_FIELDS = frozenset({"ttl", "verified", "sources"})


def run_new(words: Sequence[str]) -> int:
    """Create a page from a packaged template."""
    parsed = args.parse(NEW_SPEC, words)
    if parsed.help:
        sys.stdout.write(NEW_SPEC.help_text())
        return 0
    template = parsed.values.get("--template")
    title = parsed.values.get("--title")
    if len(parsed.words) != 1 or template is None or title is None:
        raise NEW_SPEC.usage_error()
    if template not in TEMPLATES:
        raise KbError("new: --template must be page or project")
    path = parsed.words[0]
    aliases = tuple(parsed.repeated.get("--alias", ()))
    return _locked(
        NEW_SPEC,
        "new",
        lambda root, directory: _create(root, directory, path, template, title, aliases),
    )


def run_meta(words: Sequence[str]) -> int:
    """Set or remove one supported front-matter field."""
    parsed = args.parse(META_SPEC, words)
    if parsed.help:
        sys.stdout.write(META_SPEC.help_text())
        return 0
    if len(parsed.words) < 2 or len(parsed.switches) > 1:
        raise META_SPEC.usage_error()
    article, key, *values = parsed.words
    operation = next(iter(parsed.switches), None)
    if key in UNSET_FIELDS:
        if operation != "--unset" or values:
            raise META_SPEC.usage_error()
    elif key == "title":
        if operation is not None or len(values) != 1:
            raise META_SPEC.usage_error()
    elif key == "aliases":
        if not values or (operation is not None and (operation == "--unset" or len(values) != 1)):
            raise META_SPEC.usage_error()
    else:
        raise KbError(f"edit: unsupported front-matter field: {key}")

    return _locked(
        META_SPEC,
        "edit",
        lambda root, directory: _edit_meta(root, directory, article, key, tuple(values), operation),
    )


def run_mv(words: Sequence[str]) -> int:
    """Move a page and retain its previous title as an alias when renamed."""
    parsed = args.parse(MV_SPEC, words)
    if parsed.help:
        sys.stdout.write(MV_SPEC.help_text())
        return 0
    if len(parsed.words) != 2:
        raise MV_SPEC.usage_error()
    old, new = parsed.words
    title = parsed.values.get("--title")

    def move(root: Path, directory: Path) -> str:
        batch = curate.require_page_batch(root, "mv")
        _require_page(root, old, "mv")
        target = _require_unused_path(root, new, "mv")
        curate.check_page_scope(root, batch, old, "mv")
        _scan(directory, "mv", (old, new) if title is None else (old, new, title))
        if title is not None:
            _check_names(root, old, (title,))
        note = page_move.move(
            root, directory, batch, curate.batch_path(root, batch.id), old, target, title
        )
        report = f"Moved: {old} -> {new}"
        return f"{report}\n{note}" if note else report

    return _locked(MV_SPEC, "mv", move)


def run_rm(words: Sequence[str]) -> int:
    """Remove a page after clearing its external backlinks and question contexts."""
    parsed = args.parse(RM_SPEC, words)
    if parsed.help:
        sys.stdout.write(RM_SPEC.help_text())
        return 0
    if len(parsed.words) != 1:
        raise RM_SPEC.usage_error()
    path = parsed.words[0]

    def remove(root: Path, directory: Path) -> str:
        batch = curate.require_page_batch(root, "rm")
        target = _require_page(root, path, "rm")
        curate.check_page_scope(root, batch, path, "rm")
        _scan(directory, "rm", (path,))
        linking = sorted(
            {link.source.locator.path for link in LinkIndex(root).inbound(path)} - {path}
        )
        questions = page_move.questions_with_context(root, path, "rm")
        blockers = []
        if linking:
            blockers.extend([f"rm: pages link to {path}:", *(f"  {p}" for p in linking)])
        if questions:
            blockers.extend(
                [
                    f"rm: open questions have context {path}:",
                    *(f"  {question}" for question in questions),
                    "First change the context or resolve each listed question.",
                ]
            )
        if blockers:
            raise KbError("\n".join(blockers))
        target.unlink()
        return f"Removed: {path}"

    return _locked(RM_SPEC, "rm", remove)


def run_restructure(action: str, words: Sequence[str]) -> int:
    """Run a structural edit inside a page batch."""
    spec = EXTRACT_SPEC if action == "extract" else MERGE_SPEC
    parsed = args.parse(spec, words)
    if parsed.help:
        sys.stdout.write(spec.help_text())
        return 0
    if action == "extract":
        destination = parsed.values.get("--to")
        if len(parsed.words) != 1 or destination is None:
            raise spec.usage_error()
        return _locked(
            spec,
            "edit",
            lambda root, directory: _extract(
                root,
                directory,
                parsed.words[0],
                destination,
                parsed.values,
            ),
        )
    if len(parsed.words) != 2:
        raise spec.usage_error()
    source, target = parsed.words
    return _locked(
        spec,
        "edit",
        lambda root, directory: _merge(
            root,
            directory,
            source,
            target,
            parsed.values.get("--under"),
        ),
    )


def _extract(
    root: Path,
    directory: Path,
    locator: str,
    destination: str,
    options: dict[str, str],
) -> str:
    batch = curate.require_page_batch(root, "edit")
    supplied = parse_locator(locator)
    source = _read_scoped(root, batch, supplied.path)
    _require_unused_path(root, destination, "edit")
    document = model.parse(source.relpath, source.text)
    section = page_structure.find_section(document, supplied.fragment or "")
    title = options.get("--title", section.heading)
    summary = options.get("--summary", lint.EXTRACT_PLACEHOLDER).strip()
    if not summary:
        raise KbError("edit: --summary must contain text")
    _scan(directory, "edit", (locator, destination, title, summary))
    _check_names(root, destination, (title,))
    sections.check_prose(summary)
    template = render_template(
        "page", title, page_structure.extraction_lead(source.relpath, destination)
    )
    plan = page_structure.extract(
        document, source.text, section, model.parse(destination, template), summary
    )
    edits = _structure_edits(root, plan, created=destination)
    questions = page_move.questions_with_context(root, source.relpath, "edit")
    page_move.apply_batch(
        root,
        directory,
        batch,
        curate.batch_path(root, batch.id),
        edits,
        "edit",
        created=destination,
    )
    report = [f"Extracted: {source.relpath}#{section.key} -> {destination}"]
    if summary == lint.EXTRACT_PLACEHOLDER:
        report.append(
            "Warning: unfinished extracted section summary. Replace it before publishing."
        )
    if questions:
        report.extend(
            [
                f"Open questions with context {source.relpath}:",
                *(f"  {question}" for question in questions),
                "Review their contexts after extraction.",
            ]
        )
    return "\n".join(report)


def _merge(
    root: Path,
    directory: Path,
    source_path: str,
    target_path: str,
    under: str | None,
) -> str:
    batch = curate.require_page_batch(root, "edit")
    source = _read_scoped(root, batch, source_path)
    target = _read_scoped(root, batch, target_path)
    if source.relpath == target.relpath:
        raise KbError("edit: merge requires two distinct pages")
    document = model.parse(source.relpath, source.text)
    destination = model.parse(target.relpath, target.text)
    section = page_structure.find_section(destination, under) if under is not None else None
    _scan(directory, "edit", (source_path, target_path, under or ""))
    plan = page_structure.merge(document, source.text, destination, target.text, section)
    edits = _structure_edits(root, plan, destination=destination)
    questions = page_move.question_edits(root, source.relpath, target.relpath, "edit")
    page_move.apply_batch(
        root,
        directory,
        batch,
        curate.batch_path(root, batch.id),
        edits,
        "edit",
        removed=source.relpath,
        questions=questions,
    )
    return f"Merged: {source.relpath} -> {target.relpath}"


def _read_scoped(root: Path, batch: curation.Batch, path: str) -> articles.Article:
    resolved = corpus.resolve_path(root, path, "edit")
    if resolved is None:
        raise KbError(f"edit: no such page: {path}")
    _require_page(root, resolved, "edit")
    curate.check_page_scope(root, batch, resolved, "edit")
    return articles.read(root, resolved, "edit")


def _structure_edits(
    root: Path,
    plan: page_structure.Restructure,
    *,
    created: str | None = None,
    destination: model.Document | None = None,
) -> list[page_move.Edit]:
    changes = []
    for path, text in plan.edits(root):
        target = articles.page_path(root, path, "edit")
        if path == created:
            changes.append(page_move.Edit(None, target, text.encode()))
            continue
        if destination is not None and path == destination.path:
            text = page_structure.merge_aliases(text, plan.source, destination)
        article = articles.read(root, path, "edit")
        content = (article.bom + text).encode()
        if content != article.original:
            changes.append(page_move.Edit(target, target, content))
    return changes


def _locked(spec: Spec, who: str, action: Callable[[Path, Path], str]) -> int:
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise spec.usage_error() from None
    try:
        root = load(os.environ, sys.platform, Path.home()).root
        directory = lock.git_dir(root, who)
        with lock.write_lock(directory, wait, lock.default_backend(sys.platform)):
            report = action(root, directory)
    except lock.LockBusy as busy:
        raise KbError(
            f"{who}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except KbError as error:
        if str(error).startswith(f"{who}:"):
            raise
        raise KbError(f"{who}: {error}") from error
    except (OSError, RuntimeError, ValueError) as error:
        raise KbError(f"{who}: {error}") from error
    sys.stdout.write(report + "\n")
    return 0


def _create(
    root: Path, directory: Path, path: str, template: str, title: str, aliases: tuple[str, ...]
) -> str:
    batch = curate.require_open_batch(root, "new")
    _require_unused_path(root, path, "new")
    curate.check_page_scope(root, batch, path, "new")
    _scan(directory, "new", (path, title, *aliases))
    _check_names(root, path, (title, *aliases))
    text = render_template(template, title, lint.TEMPLATE_PLACEHOLDER, aliases)
    articles.create(root, directory, path, text, "new")
    return f"Created: {path}\nWarning: unfinished page template placeholder. Replace the lead before publishing."


def render_template(template: str, title: str, lead: str, aliases: tuple[str, ...] = ()) -> str:
    """Render a page template and its required front matter."""
    body = files("kb").joinpath("data", "templates", f"{template}.md").read_text(encoding="utf-8")
    text = "---\n---\n\n" + body.format(title=_heading_text(title), lead=lead)
    text = model.edit_front_matter(text, "title", title, quoted=True)
    if aliases:
        text = model.edit_front_matter_list(text, "aliases", aliases)
    return model.edit_front_matter(text, "updated", dates.now(os.environ).date().isoformat())


def _require_page(root: Path, path: str, who: str) -> Path:
    target = articles.page_path(root, path, who)
    if not target.is_file():
        raise KbError(f"{who}: no such page: {path}")
    return target


def _require_unused_path(root: Path, path: str, who: str) -> Path:
    target = articles.page_path(root, path, who)
    if target.exists():
        raise KbError(f"{who}: path already exists: {path}")
    ignored = git.run(root, "check-ignore", "-q", "--", path)
    if ignored.returncode == 0:
        raise KbError(f"{who}: Git ignores the page path: {path}")
    if ignored.returncode != 1:
        raise KbError(
            f"{who}: cannot check whether Git ignores the page path: {ignored.stderr.strip()}"
        )
    return target


def _edit_meta(
    root: Path,
    directory: Path,
    article: str,
    key: str,
    values: tuple[str, ...],
    operation: str | None,
) -> str:
    batch = curate.require_open_batch(root, "edit")
    locator = parse_locator(article)
    if locator.fragment is not None:
        raise KbError("edit: meta takes an article without a fragment")
    path = corpus.resolve_path(root, locator.path, "edit")
    if path is None:
        raise KbError(f"edit: no article matches {article}")
    if not articles.page_path(root, path, "edit").is_file():
        raise KbError(f"edit: no such article: {path}")
    curate.check_page_scope(root, batch, path, "edit")
    original = articles.read(root, path, "edit")
    if values:
        _scan(directory, "edit", values)
        if operation == "--remove":
            _validate_names(values)
        else:
            _check_names(root, path, values)
    if key == "title":
        text, note = _edit_title(path, original.text, values[0])
    else:
        note = ""
        if operation in {"--add", "--remove"}:
            existing = model.parse_front_matter(path, original.text).items("aliases")
            requested = names.normalize(values[0])
            kept = tuple(alias for alias in existing if names.normalize(alias) != requested)
            if operation == "--add":
                values = existing if kept != existing else (*existing, *values)
            else:
                values = kept
        text = model.edit_front_matter_list(original.text, key, values)
    changed = articles.write(root, directory, original, text, "edit")
    return f"{'Edited' if changed else 'Unchanged'}: {path}{note}"


def _edit_title(path: str, text: str, title: str) -> tuple[str, str]:
    document = model.parse(path, text)
    note = ""
    if document.h1 is None:
        note = "\nNote: the article has no H1 to update."
    elif document.h1 != document.title:
        note = "\nNote: kept the existing H1 because it differs from the old title."
    elif document.h1 != title:
        lines = text.split("\n")
        position = document.h1_positions[0]
        ending = "\r" if lines[position].endswith("\r") else ""
        lines[position] = f"# {_heading_text(title)}{ending}"
        text = "\n".join(lines)
    return model.edit_front_matter(text, "title", title, quoted=True), note


def _heading_text(title: str) -> str:
    heading = title.strip()
    return heading if model.heading(f"# {heading}") == (1, heading) else heading + " #"


def _check_names(root: Path, path: str, values: tuple[str, ...]) -> None:
    """Check the supplied title and aliases against every other page's front matter."""
    _validate_names(values)
    requested = {names.normalize(value): value for value in values}
    for name in names.scan(root):
        if name.path != path and name.key in requested:
            raise KbError(
                f"page title or alias {requested[name.key]!r} is already used by {name.path}"
            )


def _validate_names(names: tuple[str, ...]) -> None:
    for name in names:
        if not name.strip() or "\0" in name or name.splitlines() != [name]:
            raise KbError("page titles and aliases must be nonempty single lines")


def _scan(directory: Path, who: str, values: tuple[str, ...]) -> None:
    found = secrets.findings(scratch.shared_directory(directory, who), "\n".join(values))
    if found:
        kinds = ", ".join(sorted({kind for kind, _ in found}))
        raise KbError(f"{who}: possible secret in page metadata ({kinds})")
