"""kb edit: place writer-supplied section text in an article.

The writer supplies whole sections, or paragraphs to append, on stdin. kb edit decides
where the text lands, checks the result,
and replaces the file atomically under the write lock. It never commits; curate finish
publishes the edits with the batch.
"""

import os
import posixpath
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from kb import (
    args,
    articles,
    corpus,
    dates,
    footnotes,
    links,
    lint,
    lock,
    model,
    scratch,
    secrets,
    sections,
)
from kb.args import Spec
from kb.commands import curate, page
from kb.context import load
from kb.errors import KbError
from kb.locators import NUMBERED, parse_locator

WHO = "edit"
PLACEMENT = frozenset({"--after", "--before"})
TAKES_TOP = frozenset({"replace", "append"})


@dataclass(frozen=True)
class SupersedeArguments:
    """Validated input for one supersede operation."""

    text: str
    text_source: str
    history: str
    label: str
    target: str


REPLACE_SPEC = Spec(
    usage="edit replace LOCATOR",
    summary=(
        "Replace section LOCATOR (ARTICLE#N or ARTICLE#N.M) with the sections on stdin. "
        "The text starts with a heading of the same level and may hold several sections, "
        "which splits one. Replace strips valid legacy section markers from stdin, including "
        "markers copied from kb read. ARTICLE#top replaces the lead between the H1 and the "
        "first H2 with prose that has no H2 or H3."
    ),
)
APPEND_SPEC = Spec(
    usage="edit append LOCATOR",
    summary=(
        "Append the paragraphs on stdin to the end of section LOCATOR's own text, before "
        "any H3 it holds, or to the end of the lead with ARTICLE#top. The text must not "
        "contain H2 or H3 headings."
    ),
)
INSERT_SPEC = Spec(
    usage="edit insert ARTICLE (--after FRAGMENT | --before FRAGMENT)",
    summary=(
        "Insert the sections on stdin after or before section FRAGMENT (N or N.M), or "
        "--after top for a new first H2. An H3 goes --after an H2 as its last H3."
    ),
    valued=PLACEMENT,
)
MOVE_SPEC = Spec(
    usage="edit move LOCATOR (--after FRAGMENT | --before FRAGMENT)",
    summary="Move section LOCATOR after or before section FRAGMENT, or --after top.",
    valued=PLACEMENT,
)
REMOVE_SPEC = Spec(usage="edit remove LOCATOR", summary="Delete section LOCATOR.")
SUPERSEDE_SPEC = Spec(
    usage="edit supersede ARTICLE#SECTION --text NEW_TEXT --history ENTRY --cite LABEL=TARGET",
    summary=(
        "Replace a section, append a dated and cited History entry, and create its footnote. "
        "Use --text - to read NEW_TEXT from stdin. Requires an open curation batch."
    ),
    valued=frozenset({"--text", "--history", "--cite"}),
)
SPECS = {
    "replace": REPLACE_SPEC,
    "append": APPEND_SPEC,
    "insert": INSERT_SPEC,
    "move": MOVE_SPEC,
    "remove": REMOVE_SPEC,
    "supersede": SUPERSEDE_SPEC,
}
SPEC = Spec(
    usage="edit {replace,append,insert,move,remove,supersede,meta,extract,merge} ...",
    summary=(
        "Place section text from stdin in a knowledge article and report the resulting "
        "locators, supersede a value with a dated History entry, edit page metadata, "
        "extract sections, or merge pages. Edits write to the worktree."
    ),
)


def run(words: Sequence[str]) -> int:
    """Dispatch one edit subcommand."""
    if not words or words[0] in args.HELP_FLAGS:
        sys.stdout.write(SPEC.help_text())
        return 0
    action, *rest = words
    if action == "meta":
        return page.run_meta(rest)
    if action in {"extract", "merge"}:
        return page.run_restructure(action, rest)
    spec = SPECS.get(action)
    if spec is None:
        raise KbError(f"Usage: kb {SPEC.usage}")
    parsed = args.parse(spec, rest)
    if parsed.help:
        sys.stdout.write(spec.help_text())
        return 0
    if len(parsed.words) != 1:
        raise spec.usage_error()
    supersede = _supersede_arguments(parsed.values) if action == "supersede" else None
    if supersede is not None and supersede.text == "-":
        supersede = SupersedeArguments(
            sys.stdin.read(), "text on stdin", supersede.history, supersede.label, supersede.target
        )
    placement = _placement(action, spec, parsed.values)
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise spec.usage_error() from None

    try:
        context = load(os.environ, sys.platform, Path.home())
        root = context.root
        relpath, fragment = _target(root, action, parsed.words[0])
        supplied = None
        if action in {"replace", "append", "insert"}:
            supplied = sys.stdin.read()
        if supersede is not None:
            _validate_citation_target(relpath, supersede.target)
        git_directory = lock.git_dir(root, WHO)
        backend = lock.default_backend(sys.platform)
        with lock.write_lock(git_directory, wait, backend):
            if supersede is None:
                report = _run_section_edit(
                    root, relpath, action, fragment, placement, supplied, git_directory
                )
            else:
                report = _run_supersede(root, relpath, fragment or "", supersede, git_directory)
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(report)
    return 0


def _placement(action: str, spec: Spec, values: dict[str, str]) -> tuple[str, str] | None:
    """The one --after or --before value that insert and move require."""
    if action not in {"insert", "move"}:
        return None
    given = [
        (name.removeprefix("--"), value) for name, value in values.items() if name in PLACEMENT
    ]
    if len(given) != 1:
        raise spec.usage_error()
    placement, anchor = given[0]
    if anchor != "top":
        anchor = parse_locator(f"x#{anchor}").fragment or ""
        if NUMBERED.fullmatch(anchor) is None:
            raise KbError(f"{WHO}: --{placement} must name a section number (N or N.M) or top")
    return placement, anchor


def _supersede_arguments(values: dict[str, str]) -> SupersedeArguments:
    """Validate command values and return structured supersede input."""
    text = values.get("--text")
    history = values.get("--history")
    citation = values.get("--cite")
    if text is None or history is None or citation is None:
        raise SUPERSEDE_SPEC.usage_error()
    label, separator, target = citation.partition("=")
    if not separator or footnotes.LABEL.fullmatch(f"[^{label}]") is None or not target.strip():
        raise KbError(f"{WHO}: --cite must be LABEL=TARGET")
    if text == "":
        raise KbError(f"{WHO}: supersede text is empty")
    if _has_heading_line(history):
        raise KbError(f"{WHO}: --history must not contain a heading line")
    if _has_heading_line(target):
        raise KbError(f"{WHO}: --cite TARGET must not contain a heading line")
    label = label.casefold()
    match = dates.ISO_DATE.match(history)
    if (
        match is None
        or dates.parse_date(match[0]) is None
        or (match.end() < len(history) and history[match.end()] not in " \t:;,.!?-")
    ):
        raise KbError(f"{WHO}: --history must start with a valid YYYY-MM-DD date")
    return SupersedeArguments(text, "supplied text", history, label, target.strip())


def _has_heading_line(text: str) -> bool:
    """Whether Markdown recognizes a heading line in supplied command text."""
    return bool(model.parse("", text).heading_lines)


def _validate_citation_target(relpath: str, target: str) -> None:
    """Accept one of the three documented footnote target forms."""
    if target.startswith("Alex, "):
        supplied_date = target.removeprefix("Alex, ")
        if dates.ISO_DATE.fullmatch(supplied_date) and dates.parse_date(supplied_date) is not None:
            return
    if target.startswith("`") and target.endswith("`"):
        raw_locator = target[1:-1]
        locator = parse_locator(raw_locator)
        if locator.path.startswith("observations/pending/") and locator.path.endswith(".md"):
            archived = raw_locator.replace("observations/pending/", "observations/archived/", 1)
            raise KbError(f"{WHO}: pending footnote observation: {raw_locator}; use {archived}")
        if locator.path.startswith("observations/archived/") and locator.path.endswith(".md"):
            return
    citation = model.parse(relpath, f"# Citation\n\n[^target]: {target}\n")
    references = links.references(citation)
    if target.startswith("[") and target.endswith(")") and len(references) == 1:
        local_target = references[0].local_target()
        if local_target is not None:
            destination = posixpath.normpath(local_target.path)
            if destination.startswith("sources/") and destination.endswith(".md"):
                return
    raise KbError(
        f"{WHO}: --cite TARGET must be a sources link, an inline-code observation locator, "
        "or Alex, YYYY-MM-DD"
    )


def _run_section_edit(
    root: Path,
    relpath: str,
    action: str,
    fragment: str | None,
    placement: tuple[str, str] | None,
    supplied: str | None,
    git_directory: Path,
) -> str:
    """Apply a regular section edit inside the caller's write lock."""
    curate.check_section_edit_scope(root, relpath, WHO)
    if supplied is not None:
        _scan(git_directory, supplied)
    article = articles.read(root, relpath, WHO)
    try:
        edited = sections.edit_with_footnotes(
            article.text, _operation(action, fragment, placement, supplied)
        )
    except sections.EditError as error:
        raise KbError(_refusal(relpath, article.text, str(error))) from error
    report = _check(root, relpath, article.text, edited)
    articles.write(root, git_directory, article, edited.text, WHO)
    return report


def _run_supersede(
    root: Path,
    relpath: str,
    fragment: str,
    values: SupersedeArguments,
    git_directory: Path,
) -> str:
    """Apply a supersede edit, retaining H3s and the meaning of existing citations."""
    batch = curate.require_open_batch(root, WHO)
    curate.check_page_scope(root, batch, relpath, WHO)
    _scan(git_directory, values.text, source=values.text_source)
    _scan(git_directory, values.history, source="--history")
    _scan(git_directory, values.target, source="--cite")
    article = articles.read(root, relpath, WHO)
    try:
        definition = sections.supersede_definition(article.text, values.label, values.target)
        entry = _history_item(values.history, values.label)
        edited = sections.edit_with_footnotes(
            article.text,
            lambda text: sections.supersede(
                text, fragment, values.text, entry, values.label, definition
            ),
            tight_additions=True,
        )
    except sections.EditError as error:
        raise KbError(_refusal(relpath, article.text, str(error))) from error
    new_document = model.parse(relpath, edited.text)
    history = sections._h2_named(new_document, "History")
    extra_written = () if history is None else (history,)
    report = _check(root, relpath, article.text, edited, extra_written=extra_written)
    articles.write(root, git_directory, article, edited.text, WHO)
    return report


def _history_item(entry: str, label: str) -> str:
    """Format one dated History entry and keep multiline text in the list item."""
    lines = entry.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n").split("\n")
    formatted = [f"- {lines[0]}", *(f"  {line}" if line else "" for line in lines[1:])]
    last_content = max(index for index, line in enumerate(formatted) if line.strip())
    formatted[last_content] += f"[^{label}]"
    return "\n".join(formatted)


def _target(root: Path, action: str, word: str) -> tuple[str, str | None]:
    """The article under knowledge/ and the numbered section the action needs."""
    locator = parse_locator(word)
    relpath = corpus.resolve_path(root, locator.path, WHO)
    if relpath is None:
        raise KbError(f'{WHO}: no article matches "{locator.path}"')
    if not relpath.startswith("knowledge/") or not relpath.endswith(".md"):
        raise KbError(f"{WHO}: the article must be a Markdown file under knowledge/: {relpath}")
    if not (root / relpath).is_file():
        raise KbError(f"{WHO}: no such article: {relpath}")
    takes_section = action in {"replace", "append", "move", "remove", "supersede"}
    fragment = locator.fragment
    if action == "supersede" and fragment == "top":
        raise KbError(f"{WHO}: supersede cannot target #top; choose a numbered section")
    if action in TAKES_TOP and fragment == "top":
        return relpath, fragment
    if takes_section and (fragment is None or NUMBERED.fullmatch(fragment) is None):
        if action in TAKES_TOP:
            raise KbError(f"{WHO}: {action} needs a section locator: ARTICLE#N, #N.M, or #top")
        raise KbError(f"{WHO}: {action} needs a numbered section locator: ARTICLE#N or #N.M")
    if not takes_section and fragment is not None:
        raise KbError(f"{WHO}: {action} takes an article without a fragment: {word}")
    return relpath, fragment


def _operation(
    action: str,
    fragment: str | None,
    placement: tuple[str, str] | None,
    supplied: str | None,
) -> Callable[[str], sections.Edited]:
    """The pure edit for one action, bound to its arguments."""
    key = fragment or ""
    text = supplied or ""
    if key == "top" and action == "replace":
        return lambda article: sections.replace_top(article, text)
    if key == "top" and action == "append":
        return lambda article: sections.append_top(article, text)
    if action == "replace":
        return lambda article: sections.replace(article, key, text)
    if action == "append":
        return lambda article: sections.append(article, key, text)
    if action == "remove":
        return lambda article: sections.remove(article, key)
    assert placement is not None
    where, anchor = cast(tuple[sections.Placement, str], placement)
    if action == "insert":
        return lambda article: sections.insert(article, anchor, where, text)
    return lambda article: sections.move(article, key, anchor, where)


def _scan(git_directory: Path, text: str, *, source: str = "text on stdin") -> None:
    """Refuse writer text that matches a secret check before anything is written."""
    found = secrets.findings(scratch.shared_directory(git_directory, WHO), text)
    if found:
        lines = sorted({line for _, line in found})
        kinds = ", ".join(sorted({kind for kind, _ in found}))
        listing = ", ".join(str(line) for line in lines)
        description = {
            "text on stdin": "the text on stdin",
            "supplied text": "the supplied text",
        }.get(source, source)
        raise KbError(f"{WHO}: possible secret in {description} ({kinds}) at line {listing}")


def _check(
    root: Path,
    relpath: str,
    before: str,
    edited: sections.Edited,
    *,
    extra_written: Sequence[model.Section] = (),
) -> str:
    """Refuse new lint errors, then report written sections, renumbering, and new warnings."""
    old = model.parse(relpath, before)
    new = model.parse(relpath, edited.text)
    old_findings = lint.check_document(old) + lint.reference_findings(root, old, {relpath: old})
    new_findings = lint.check_document(new) + lint.reference_findings(root, new, {relpath: new})
    errors = _added(old_findings, new_findings, "error")
    if errors:
        details = "\n".join(f"  {item.path}:{item.line}: {item.message}" for item in errors)
        raise KbError(f"{WHO}: the edit would add lint errors; nothing was written:\n{details}")

    lines = [f"Edited: {relpath}"]
    written = edited.written
    if written is not None and new.body_start <= written.start < new.top_end:
        lines.append(f"  {relpath}#top | {new.h1 or new.title or ''}")
    lines.extend(f"  {relpath}#{item.key} | {item.heading}" for item in _written(new, edited))
    written_keys = {item.key for item in _written(new, edited)}
    lines.extend(
        f"  {relpath}#{item.key} | {item.heading}"
        for item in extra_written
        if item.key not in written_keys
    )
    lines.extend(_renumbered(relpath, old, new))
    lines.extend(
        f"Warning: {item.path}:{item.line}: {item.message}"
        for item in _added(old_findings, new_findings, "warning")
    )
    return "\n".join(lines) + "\n"


def _added(
    old: Sequence[lint.Finding], new: Sequence[lint.Finding], severity: str
) -> list[lint.Finding]:
    """Findings of a severity that the edit added, matched by message, not by line."""
    known = Counter(item.message for item in old if item.severity == severity)
    added: list[lint.Finding] = []
    for item in new:
        if item.severity != severity:
            continue
        if known[item.message]:
            known[item.message] -= 1
        else:
            added.append(item)
    return added


def _written(document: model.Document, edited: sections.Edited) -> list[model.Section]:
    """Sections that start in the written lines, else the innermost one holding them."""
    span = edited.written
    if span is None:
        return []
    started = [item for item in document.sections if span.start <= item.start < span.end]
    if started:
        return started
    holders = [item for item in document.sections if item.start < span.start < item.end]
    return holders[-1:]


def _renumbered(relpath: str, old: model.Document, new: model.Document) -> list[str]:
    """Sections whose number changed, matched by a level and heading unique in both."""

    def unique(document: model.Document) -> dict[tuple[int, str], str]:
        counts = Counter((item.level, item.heading) for item in document.sections)
        return {
            (item.level, item.heading): item.key
            for item in document.sections
            if counts[(item.level, item.heading)] == 1
        }

    before = unique(old)
    after = unique(new)
    return [
        f"Renumbered: {relpath}#{before[name]} -> #{after[name]} | {name[1]}"
        for name in before
        if name in after and before[name] != after[name]
    ]


def _refusal(relpath: str, text: str, reason: str) -> str:
    """A refusal that lists the article's locators when a section was not found."""
    message = f"{WHO}: {reason}"
    if reason.startswith("no section"):
        document = model.parse(relpath, text)
        listing = [f"  {relpath}#{item.key} | {item.heading}" for item in document.sections]
        message = "\n".join([f"{message}. Its sections:", *listing])
    return message
