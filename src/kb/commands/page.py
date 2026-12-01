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
    dates,
    git,
    lint,
    lock,
    model,
    names,
    page_move,
    scratch,
    secrets,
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
        "with one alias. Use --unset for ttl, verified, sources, or conflict. "
        "Requires an open curation batch."
    ),
    switches=frozenset({"--unset", "--add", "--remove"}),
)
MV_SPEC = Spec(
    usage="mv OLD NEW [--title NEW_TITLE]",
    summary="Move a page and update links and open question contexts in a page batch.",
    valued=frozenset({"--title"}),
)
RM_SPEC = Spec(
    usage="rm PATH",
    summary="Remove a page with no incoming knowledge links in a page batch.",
)
TEMPLATES = ("page", "project")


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
    if key in lint.RETIRED_PAGE_FIELDS:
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
        page_move.move(
            root, directory, batch, curate.batch_path(root, batch.id), old, target, title
        )
        return f"Moved: {old} -> {new}"

    return _locked(MV_SPEC, "mv", move)


def run_rm(words: Sequence[str]) -> int:
    """Remove a page only after its incoming links have been cleared."""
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
        linking = sorted({link.source.locator.path for link in LinkIndex(root).inbound(path)})
        if linking:
            raise KbError("\n".join([f"rm: pages link to {path}:", *(f"  {p}" for p in linking)]))
        target.unlink()
        return f"Removed: {path}"

    return _locked(RM_SPEC, "rm", remove)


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
    body = files("kb").joinpath("data", "templates", f"{template}.md").read_text(encoding="utf-8")
    heading = title.strip()
    if model.heading(f"# {heading}") != (1, heading):
        heading += " #"
    text = "---\n---\n\n" + body.format(title=heading, lead=lint.TEMPLATE_PLACEHOLDER)
    text = model.edit_front_matter(text, "title", title, quoted=True)
    if aliases:
        text = model.edit_front_matter_list(text, "aliases", aliases)
    text = model.edit_front_matter(text, "updated", dates.now(os.environ).date().isoformat())
    articles.create(root, directory, path, text, "new")
    return f"Created: {path}\nWarning: unfinished page template placeholder. Replace the lead before publishing."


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
        text = model.edit_front_matter(original.text, key, values[0], quoted=True)
    else:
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
    return f"{'Edited' if changed else 'Unchanged'}: {path}"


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
