"""kb questions: list open questions, or include resolved questions."""

import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from kb import areas, args, corpus, evidence, locators, question, search, snapshot
from kb.args import Spec
from kb.context import Context, load
from kb.errors import KbError

WHO = "questions"
OPEN = "questions/open"
RESOLVED = "questions/resolved"
DEFAULT_LIMIT = 20
READ_WITH = "Read with: kb read <locator>"
SPEC = Spec(
    usage="questions [--context PATH] [--kind gap|conflict|proposal] [--all] [--limit N]",
    summary=(
        "List open questions, with context and a locator for each. --context includes questions "
        "about that area and its descendants; --all also includes resolved questions. Proposals "
        "are counted by default and listed by target with --kind proposal."
    ),
    valued=frozenset({"--context", "--kind", "--limit"}),
    switches=frozenset({"--all"}),
)


@dataclass(frozen=True)
class Row:
    """The fields printed for one open or resolved question."""

    path: str
    created: date | None
    status: str
    context: str
    title: str


def run(words: Sequence[str]) -> int:
    """Run kb questions and print the selected question rows."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if parsed.words:
        raise SPEC.usage_error()
    limit = args.positive_int(parsed.values.get("--limit", str(DEFAULT_LIMIT)), "--limit")
    kind_filter = parsed.values.get("--kind")
    if kind_filter is not None and kind_filter not in {"gap", "conflict", "proposal"}:
        raise KbError(f"{WHO}: --kind must be gap, conflict, or proposal")
    try:
        context = load(os.environ, sys.platform, Path.home())
        supplied_scope = parsed.values.get("--context")
        resolver = areas.PathResolver(snapshot.Worktree(context.root))
        scope = _scope(context.root, supplied_scope, resolver)
        if supplied_scope is not None and scope is None:
            sys.stdout.write("No questions match.\n")
            return 0
        sys.stdout.write(
            answer(
                context,
                "--all" in parsed.switches,
                limit,
                scope,
                resolver=resolver,
                kind_filter=kind_filter,
            )
        )
    except KbError as error:
        message = str(error)
        if message.startswith(f"{WHO}:"):
            raise
        raise KbError(f"{WHO}: {message}") from error
    except (OSError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    return 0


def answer(
    context: Context,
    include_resolved: bool,
    limit: int,
    scope: str | None,
    *,
    resolver: areas.PathResolver | None = None,
    kind_filter: str | None = None,
) -> str:
    """The formatted listing for all matching questions before the output limit."""
    if kind_filter == "proposal":
        if scope is not None:
            return "No proposals match.\n"
        return _proposal_listing(context.root, limit)

    rows = _rows(context.root, include_resolved, scope, resolver, kind_filter)
    proposal_count = _proposal_count(context.root) if kind_filter is None else 0
    if not rows:
        output = "No questions match.\n"
        return output + _proposal_count_line(proposal_count)
    shown = rows[:limit]
    lines = [f"Questions: {len(rows)}; shown: {len(shown)}"]
    lines.extend(
        f"{row.path} | {row.created.isoformat() if row.created else ''} | {row.status} | "
        f"{row.context} | {row.title}"
        for row in shown
    )
    lines.append(READ_WITH)
    if proposal_count:
        lines.append("")
        lines.append(_proposal_count_text(proposal_count))
    return "\n".join(lines) + "\n"


def _scope(root: Path, value: str | None, resolver: areas.PathResolver | None = None) -> str | None:
    """Validate a supplied context and resolve it, retaining safe missing areas."""
    if value is None:
        return None
    path_resolver = areas.PathResolver(snapshot.Worktree(root)) if resolver is None else resolver
    return path_resolver.storage_area(value, WHO)


def _rows(
    root: Path,
    include_resolved: bool,
    scope: str | None,
    resolver: areas.PathResolver | None = None,
    kind_filter: str | None = None,
) -> list[Row]:
    """Read selected question documents once, filter, and sort by date then path."""
    path_resolver = areas.PathResolver(snapshot.Worktree(root)) if resolver is None else resolver
    directories = (OPEN, RESOLVED) if include_resolved else (OPEN,)
    paths = sorted(
        {path for directory in directories for path in corpus.markdown_files(root, directory)}
    )
    rows = []
    for path in paths:
        document = corpus.read_document(root, path)
        kind = question.kind(document)
        if kind == "proposal" or (kind_filter is not None and kind != kind_filter):
            continue
        context_area = path_resolver.canonical_area(document.scalar("context"))
        if scope is not None and not _within(context_area, scope):
            continue
        raw_context = document.scalar("context")
        rows.append(
            Row(
                path=path,
                created=evidence.created_date(document),
                status="resolved" if path.startswith(f"{RESOLVED}/") else "open",
                context=raw_context
                if context_area is not None and raw_context is not None
                else "-",
                title=search.clip(locators.display_title(document), evidence.TITLE_WIDTH),
            )
        )
    return sorted(rows, key=_sort_key)


def _proposal_listing(root: Path, limit: int) -> str:
    """List open proposals in target order, with each target's questions date-sorted."""
    grouped: dict[str, list[Row]] = {}
    for path in corpus.markdown_files(root, OPEN):
        document = corpus.read_document(root, path)
        if question.kind(document) != "proposal":
            continue
        target = document.scalar("target") or "-"
        grouped.setdefault(target, []).append(
            Row(
                path=path,
                created=evidence.created_date(document),
                status="open",
                context="-",
                title=search.clip(locators.display_title(document), evidence.TITLE_WIDTH),
            )
        )
    count = sum(len(rows) for rows in grouped.values())
    if count == 0:
        return "No proposals queued.\n"

    shown = 0
    lines = [f"Proposals: {count}; shown: {min(count, limit)}; targets: {len(grouped)}"]
    for target in sorted(grouped):
        remaining = limit - shown
        if remaining <= 0:
            break
        rows = sorted(grouped[target], key=_sort_key)[:remaining]
        lines.append(f"Target: {target}")
        lines.extend(
            f"{row.path} | {row.created.isoformat() if row.created else ''} | {row.title}"
            for row in rows
        )
        shown += len(rows)
    lines.append(READ_WITH)
    return "\n".join(lines) + "\n"


def _proposal_count(root: Path) -> int:
    """Count open proposals for the default one-line queue notice."""
    return sum(
        question.kind(corpus.read_document(root, path)) == "proposal"
        for path in corpus.markdown_files(root, OPEN)
    )


def _proposal_count_line(count: int) -> str:
    """An optional final queue line, including its newline when present."""
    return "" if count == 0 else _proposal_count_text(count) + "\n"


def _proposal_count_text(count: int) -> str:
    noun = "proposal" if count == 1 else "proposals"
    return f"{count} {noun} queued (kb questions --kind proposal)"


def _within(context_area: str | None, scope: str) -> bool:
    """Whether a normalized question context equals or descends from scope."""
    return context_area is not None and (
        context_area == scope or context_area.startswith(scope + "/")
    )


def _sort_key(row: Row) -> tuple[bool, int, str]:
    """Newest valid date first, invalid dates last, then content-relative path."""
    return (row.created is None, -row.created.toordinal() if row.created else 0, row.path)
