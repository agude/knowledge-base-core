"""Local curation batch selection and progress reporting."""

import dataclasses
import hashlib
import os
import shlex
import socket
import stat
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import cast

from kb import (
    archive,
    args,
    articles,
    commit,
    config,
    corpus,
    curate_conflicts,
    curate_rewrite,
    curation,
    curation_refs,
    curation_view,
    dates,
    evidence,
    git,
    git_paths,
    git_status,
    lint,
    locators,
    lock,
    model,
    observation,
    publish,
    question,
    remote,
    scratch,
    secrets,
    snapshot,
)
from kb.args import Spec
from kb.commands import recall as recall_command
from kb.commands import sync as sync_command
from kb.content_paths import fixed_directory
from kb.context import Context, load
from kb.curate_conflicts import git_output as _git_output
from kb.curate_conflicts import is_ancestor as _is_ancestor
from kb.errors import KbError
from kb.platform import config_file

WHO = "curate"
PENDING = "observations/pending"
ARCHIVED = "observations/archived"
BATCHES = "observations/batches"
MAX_REPORT_ITEMS = curation.MAX_REPORT_ITEMS
START_SPEC = Spec(
    usage=(
        "curate start [--no-sync] --max-bytes N [FILENAME...]\n"
        "       kb curate start [--no-sync] --observation ID\n"
        "       kb curate start --stale N\n"
        "       kb curate start --pages PATH... [--title TEXT]"
    ),
    summary=(
        "--max-bytes synchronizes with origin, then selects pending observations using a byte "
        "budget. N counts the UTF-8 bytes that next shows, so a transcript counts its curation "
        "view. --no-sync skips synchronization for offline work and records the batch as local. "
        "--observation selects one pending item without a byte budget. "
        "--stale opens a local page batch over the oldest dated pages and requires a prior sync. "
        "--pages opens a local batch scoped to existing Markdown pages under knowledge/."
    ),
    valued=frozenset({"--max-bytes", "--observation", "--stale", "--title"}),
    switches=frozenset({"--no-sync", "--pages"}),
)
STATUS_SPEC = Spec(
    usage="curate status RUN",
    summary="Show local batch progress and any commands needed to recover or drop an item.",
)
NEXT_SPEC = Spec(
    usage="curate next RUN [--query TEXT]",
    summary=(
        "Show the next unchanged observation with matching curated sections and open questions. "
        "A transcript's shell blocks are shown as stubs that name the kb read locator for the "
        "full commands. --query overrides the observation title for related context."
    ),
    valued=frozenset({"--query"}),
)
COMPLETE_SPEC = Spec(
    usage="curate complete RUN FILENAME --disposition DISPOSITION [--reason TEXT] [LOCATOR...]",
    summary=(
        "Record an observation outcome and archive it. Incorporated and duplicate outcomes need "
        "knowledge locators; ephemeral outcomes need a reason."
    ),
    valued=frozenset({"--disposition", "--reason"}),
)
DEFER_SPEC = Spec(
    usage="curate defer RUN FILENAME --reason TEXT",
    summary="Keep an unchanged pending observation for a later local batch.",
    valued=frozenset({"--reason"}),
)
DROP_SPEC = Spec(
    usage="curate drop RUN FILENAME --reason TEXT",
    summary="Drop a pending member whose input is missing or changed.",
    valued=frozenset({"--reason"}),
)
ABANDON_SPEC = Spec(
    usage="curate abandon RUN",
    summary="Remove an untouched batch or clear refs left by a skipped batch commit.",
)
AMEND_SPEC = Spec(
    usage="curate amend RUN FILENAME LOCATOR...",
    summary=(
        "Replace the destinations of a completed incorporated or duplicate member before the "
        "batch is committed."
    ),
)
FINISH_SPEC = Spec(
    usage="curate finish [RUN] [--no-push]",
    summary=(
        "Check for overlapping hand edits, commit a settled batch's publication set once, "
        "then push. Omit RUN to finish the open batch. --no-push stops after the local commit."
    ),
    switches=frozenset({"--no-push"}),
)
REBASE_SPEC = Spec(
    usage="curate rebase RUN SHA [--keep COMMIT ...]",
    summary=(
        "Rebase onto the exact commit that was reviewed. After an upstream rewrite, "
        "repeat --keep for each non-batch commit to replay."
    ),
    repeated=frozenset({"--keep"}),
)
SPEC = Spec(
    usage=("curate {start,status,next,complete,amend,defer,drop,abandon,finish,rebase,triage} ..."),
    summary=(
        "Manage curation batches. Start selects bounded input or opens a page batch; status reports "
        "persisted progress and local publication state without changing files or contacting "
        "origin. Complete archives unchanged observations and records outcomes and destinations. "
        "Amend corrects a completed member's destinations. Rebase places a reviewed batch "
        "on the exact commit supplied. Finish "
        "renumbers destinations whose heading moved, validates "
        "a settled batch, commits it once, and pushes it. Triage archives pending transcripts "
        "that curation skips."
    ),
)


@dataclass(frozen=True)
class QueueEntry:
    """One eligible pending observation, its parsed document, and its metadata warnings."""

    snapshot: curation.PendingInput
    warnings: tuple[str, ...]
    document: model.Document


def run(words: Sequence[str]) -> int:
    """Dispatch local curation batch commands."""
    if not words or words[0] in args.HELP_FLAGS:
        sys.stdout.write(SPEC.help_text())
        return 0
    command, *arguments = words
    if command == "finish":
        return _finish_command(arguments)
    if command == "rebase":
        return _rebase_command(arguments)
    if command == "start":
        return _start_command(arguments)
    if command == "status":
        return _status_command(arguments)
    if command == "next":
        return _next_command(arguments)
    if command == "complete":
        return _complete_command(arguments)
    if command == "amend":
        return _amend_command(arguments)
    if command == "defer":
        return _defer_command(arguments)
    if command == "drop":
        return _drop_command(arguments)
    if command == "abandon":
        return _abandon_command(arguments)
    if command == "triage":
        # curate_triage builds on this module's helpers, so it is imported when it runs.
        from kb.commands import curate_triage

        return curate_triage.run(arguments)
    raise KbError(f"Usage: kb {SPEC.usage}")


def _start_command(words: Sequence[str]) -> int:
    parsed = args.parse(START_SPEC, words)
    if parsed.help:
        sys.stdout.write(START_SPEC.help_text())
        return 0
    raw_budget = parsed.values.get("--max-bytes")
    observation_id = parsed.values.get("--observation")
    raw_stale_limit = parsed.values.get("--stale")
    page_batch = "--pages" in parsed.switches
    title = parsed.values.get("--title")
    modes = sum(value is not None for value in (raw_budget, observation_id, raw_stale_limit))
    if page_batch:
        modes += 1
    if modes != 1:
        raise START_SPEC.usage_error()

    if page_batch:
        if not parsed.words or raw_budget is not None or "--no-sync" in parsed.switches:
            raise START_SPEC.usage_error()
    elif observation_id is not None or raw_stale_limit is not None:
        if parsed.words or title is not None:
            raise START_SPEC.usage_error()
        if raw_stale_limit is not None and "--no-sync" in parsed.switches:
            raise START_SPEC.usage_error()
    elif raw_budget is None or title is not None:
        raise START_SPEC.usage_error()
    if raw_budget is not None and (not raw_budget.isascii() or not raw_budget.isdigit()):
        raise KbError(f"{WHO}: --max-bytes must be a nonnegative ASCII decimal integer")
    stale_limit = (
        args.positive_int(raw_stale_limit, "--stale") if raw_stale_limit is not None else None
    )
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise START_SPEC.usage_error() from None

    try:
        context = load(os.environ, sys.platform, Path.home())
        git_directory = lock.git_dir(context.root, WHO)
        backend = lock.default_backend(sys.platform)
        synchronize = "--no-sync" not in parsed.switches
        with lock.write_lock(git_directory, wait, backend):
            if raw_budget is None:
                if page_batch:
                    return _start_pages(context.root, git_directory, tuple(parsed.words), title)
                if observation_id is not None:
                    return _start_observation(
                        context,
                        git_directory,
                        observation_id,
                        synchronize="--no-sync" not in parsed.switches,
                    )
                assert stale_limit is not None
                return _start_stale(context.root, git_directory, stale_limit)
            return _start(
                context,
                git_directory,
                int(raw_budget),
                parsed.words,
                synchronize=synchronize,
            )
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except curation.SelectionError as error:
        raise KbError(f"{WHO}: {error}") from error
    except curation.StateError as error:
        raise KbError(f"{WHO}: {error}") from error
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error


def _status_command(words: Sequence[str]) -> int:
    parsed = args.parse(STATUS_SPEC, words)
    if parsed.help:
        sys.stdout.write(STATUS_SPEC.help_text())
        return 0
    if len(parsed.words) != 1:
        raise STATUS_SPEC.usage_error()
    try:
        context = load(os.environ, sys.platform, Path.home())
        batch = _read_batch(context.root, parsed.words[0])
        status, exit_code = _status(context.root, batch)
    except curation.StateError as error:
        raise KbError(f"{WHO}: {error}") from error
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(status)
    return exit_code


def _next_command(words: Sequence[str]) -> int:
    parsed = args.parse(NEXT_SPEC, words)
    if parsed.help:
        sys.stdout.write(NEXT_SPEC.help_text())
        return 0
    if len(parsed.words) != 1:
        raise NEXT_SPEC.usage_error()
    try:
        context = load(os.environ, sys.platform, Path.home())
        batch = _read_batch(context.root, parsed.words[0])
        output, exit_code = _next(context, batch, parsed.values.get("--query"))
    except curation.StateError as error:
        raise KbError(f"{WHO}: {error}") from error
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(output)
    return exit_code


def _complete_command(words: Sequence[str]) -> int:
    parsed = args.parse(COMPLETE_SPEC, words)
    if parsed.help:
        sys.stdout.write(COMPLETE_SPEC.help_text())
        return 0
    if len(parsed.words) < 2:
        raise COMPLETE_SPEC.usage_error()
    raw_disposition = parsed.values.get("--disposition")
    if raw_disposition not in {"incorporated", "duplicate", "ephemeral"}:
        raise KbError("curate: --disposition must be incorporated, duplicate, or ephemeral")
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise COMPLETE_SPEC.usage_error() from None

    try:
        context = load(os.environ, sys.platform, Path.home())
        git_directory = lock.git_dir(context.root, WHO)
        backend = lock.default_backend(sys.platform)
        with lock.write_lock(git_directory, wait, backend):
            batch = _read_batch(context.root, parsed.words[0])
            output = _complete(
                context,
                git_directory,
                batch,
                parsed.words[1],
                cast(curation.Disposition, raw_disposition),
                parsed.words[2:],
                parsed.values.get("--reason"),
            )
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except curation.StateError as error:
        raise KbError(f"{WHO}: {error}") from error
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(output)
    return 0


def _amend_command(words: Sequence[str]) -> int:
    parsed = args.parse(AMEND_SPEC, words)
    if parsed.help:
        sys.stdout.write(AMEND_SPEC.help_text())
        return 0
    if len(parsed.words) < 3:
        raise AMEND_SPEC.usage_error()
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise AMEND_SPEC.usage_error() from None

    try:
        context = load(os.environ, sys.platform, Path.home())
        git_directory = lock.git_dir(context.root, WHO)
        backend = lock.default_backend(sys.platform)
        with lock.write_lock(git_directory, wait, backend):
            batch = _read_batch(context.root, parsed.words[0])
            output = _amend(context.root, git_directory, batch, parsed.words[1], parsed.words[2:])
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except curation.StateError as error:
        raise KbError(f"{WHO}: {error}") from error
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(output)
    return 0


def _defer_command(words: Sequence[str]) -> int:
    return _transition_command(words, DEFER_SPEC, "deferred")


def _drop_command(words: Sequence[str]) -> int:
    return _transition_command(words, DROP_SPEC, "dropped")


def _abandon_command(words: Sequence[str]) -> int:
    """Remove an untouched batch or refs orphaned by a skipped batch commit."""
    parsed = args.parse(ABANDON_SPEC, words)
    if parsed.help:
        sys.stdout.write(ABANDON_SPEC.help_text())
        return 0
    if len(parsed.words) != 1:
        raise ABANDON_SPEC.usage_error()
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise ABANDON_SPEC.usage_error() from None

    try:
        context = load(os.environ, sys.platform, Path.home())
        root = context.root
        git_directory = lock.git_dir(root, WHO)
        backend = lock.default_backend(sys.platform)
        with lock.write_lock(git_directory, wait, backend):
            run_id = parsed.words[0]
            curation.validate_run_id(run_id)
            directory = _fixed_directory(root, BATCHES, create=False, optional=True)
            manifest_path = None if directory is None else directory / f"{run_id}.json"
            if manifest_path is None or not (manifest_path.exists() or manifest_path.is_symlink()):
                return _clear_stranded_refs(root, run_id)
            batch = _read_batch(root, run_id)
            if _committed_batch(root, batch) is not None:
                raise KbError(
                    f"{WHO}: batch is committed; publish it with kb curate finish {batch.id}"
                )
            if any(member.status != "pending" for member in batch.members):
                raise KbError(
                    f"{WHO}: batch has recorded member decisions; settle remaining members and "
                    f"finish it with kb curate finish {batch.id}"
                )
            _require_index_clean(root)
            manifest = f"{BATCHES}/{batch.id}.json"
            dirty = remote.dirty_paths(root)
            if set(dirty) != {manifest}:
                raise KbError(
                    f"{WHO}: cannot abandon a batch with worktree changes; finish it or preserve "
                    f"the changed files first: {_listing(dirty)}"
                )
            batch_path(root, batch.id).unlink()
            curation_refs.delete(root, batch.id)
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except curation.StateError as error:
        raise KbError(f"{WHO}: {error}") from error
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(f"Abandoned batch {batch.id}.\n")
    return 0


def _transition_command(words: Sequence[str], spec: Spec, outcome: str) -> int:
    """Run a locked reason-bearing transition that only replaces the manifest."""
    parsed = args.parse(spec, words)
    if parsed.help:
        sys.stdout.write(spec.help_text())
        return 0
    reason = parsed.values.get("--reason")
    if len(parsed.words) != 2 or reason is None:
        raise spec.usage_error()
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise spec.usage_error() from None

    try:
        context = load(os.environ, sys.platform, Path.home())
        git_directory = lock.git_dir(context.root, WHO)
        backend = lock.default_backend(sys.platform)
        with lock.write_lock(git_directory, wait, backend):
            batch = _read_batch(context.root, parsed.words[0])
            output = _transition_member(
                context,
                git_directory,
                batch,
                parsed.words[1],
                reason,
                outcome,
            )
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except curation.StateError as error:
        raise KbError(f"{WHO}: {error}") from error
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(output)
    return 0


def _start(
    context: Context,
    git_directory: Path,
    max_bytes: int | None,
    explicit_names: Sequence[str],
    *,
    synchronize: bool,
    observation_id: str | None = None,
) -> int:
    """Validate gates, synchronize, snapshot the chosen inputs, and publish one manifest."""
    root = context.root
    require_clean_tree(root)
    check_existing_batches(root)
    if synchronize:
        _synchronize(root, git_directory)
    else:
        _refuse_unpublished_batch(root)
    entries = _with_shown_bytes(pending_entries(root))
    if observation_id is not None:
        filename = _resolve_pending_observation(root, observation_id, entries)
        entry = next(item for item in entries if item.snapshot.filename == filename)
        if entry.document.scalar("source") == "session-transcript":
            from kb.commands import curate_triage

            if curate_triage.would_select(root, filename):
                raise KbError(
                    f"{WHO}: {PENDING}/{filename} is selected by kb curate triage; "
                    "triage it instead of opening a curation batch"
                )
        max_bytes = entry.snapshot.size
        explicit_names = (filename,)
    assert max_bytes is not None
    base_commit = head_commit(root)
    selection = curation.select(
        [entry.snapshot for entry in entries],
        max_bytes,
        explicit_names if explicit_names else None,
    )
    question_documents = corpus.Documents(root)
    open_question_count = sum(
        question.kind(question_documents.read(path)) != "proposal"
        for path in corpus.markdown_files(root, "questions/open")
    )

    if not selection.selected:
        sys.stdout.write(
            _start_report(
                None,
                max_bytes,
                len(entries),
                selection,
                entries,
                open_question_count,
                show_budget=observation_id is None,
            )
        )
        if not entries:
            sys.stdout.write("No pending observations.\n")
        else:
            sys.stdout.write(f"No observations fit --max-bytes {max_bytes}.\n")
        return 1

    now = dates.now(os.environ)
    members = [
        curation.make_member(item.filename, item.content, item.size) for item in selection.selected
    ]
    batch = curation.make_batch(
        curation.make_run_id(now, os.urandom(4).hex()),
        now,
        max_bytes,
        members,
        synchronized=synchronize,
        base_commit=base_commit,
    )
    _save_new_batch(root, git_directory, batch)
    if not synchronize:
        sys.stdout.write("Not synchronized: local batch\n")
    sys.stdout.write(
        _start_report(
            batch.id,
            max_bytes,
            len(entries),
            selection,
            entries,
            open_question_count,
            show_budget=observation_id is None,
        )
    )
    return 0


def _start_pages(root: Path, git_directory: Path, pages: tuple[str, ...], title: str | None) -> int:
    _check_page_start(root)
    for page in pages:
        if not articles.page_path(root, page, WHO).is_file():
            raise KbError(f"{WHO}: no such page: {page}")
    return _open_page_batch(root, git_directory, pages, title)


def _start_stale(root: Path, git_directory: Path, limit: int) -> int:
    """Open a local page batch over the oldest pages with dated Status or Open items."""
    _check_page_start(root)
    documents = [
        corpus.read_document(root, path) for path in corpus.markdown_files(root, "knowledge")
    ]
    stale_pages = lint.stale_pages(documents, limit)
    if not stale_pages:
        sys.stdout.write("No dated pages in Status or Open items.\n")
        return 0
    return _open_page_batch(
        root,
        git_directory,
        tuple(page.path for page in stale_pages),
        "Recheck stale facts",
    )


def _check_page_start(root: Path) -> None:
    """Apply the gates shared by local page batch start modes."""
    require_clean_tree(root)
    check_existing_batches(root)
    _refuse_unpublished_batch(root)


def _open_page_batch(
    root: Path, git_directory: Path, pages: tuple[str, ...], title: str | None
) -> int:
    """Create a local page batch after its pages and start gates have been checked."""
    now = dates.now(os.environ)
    batch = curation.make_batch(
        curation.make_run_id(now, os.urandom(4).hex()),
        now,
        0,
        (),
        base_commit=head_commit(root),
        pages=pages,
        title=title,
    )
    _scan_message(git_directory, "\n".join([*pages, title or ""]), supplied=True)
    _save_new_batch(root, git_directory, batch)
    sys.stdout.write(f"Created batch: {batch.id}\n")
    sys.stdout.write(_page_batch_scope(batch, root) + "\n")
    return 0


def _start_observation(
    context: Context,
    git_directory: Path,
    observation_id: str,
    *,
    synchronize: bool,
) -> int:
    """Create a normal observation batch containing one explicit pending item."""
    return _start(
        context,
        git_directory,
        None,
        (),
        synchronize=synchronize,
        observation_id=observation_id,
    )


def _resolve_pending_observation(root: Path, identifier: str, entries: Sequence[QueueEntry]) -> str:
    """Resolve a filename, stem, or pending path to one eligible observation."""
    pending_names = {entry.snapshot.filename for entry in entries}
    if identifier.startswith(f"{PENDING}/"):
        filename = identifier.removeprefix(f"{PENDING}/")
        if not _valid_observation_filename(filename):
            raise KbError(f"{WHO}: pending observation not found: {identifier}")
        archived_path = f"{ARCHIVED}/{filename}"
        if _member_file_exists(root, ARCHIVED, filename):
            raise KbError(f"{WHO}: observation is not pending: {archived_path}")
        if filename in pending_names:
            return filename
        raise KbError(f"{WHO}: pending observation not found: {identifier}")
    if identifier.startswith(f"{ARCHIVED}/"):
        filename = identifier.removeprefix(f"{ARCHIVED}/")
        if not _valid_observation_filename(filename):
            raise KbError(f"{WHO}: pending observation not found: {identifier}")
        archived_path = f"{ARCHIVED}/{filename}"
        if _member_file_exists(root, ARCHIVED, filename):
            message = f"{WHO}: observation is not pending: {archived_path}"
            if filename in pending_names:
                message += f"; use {PENDING}/{filename} or {Path(filename).stem}"
            raise KbError(message)
        raise KbError(f"{WHO}: pending observation not found: {identifier}")
    if "/" in identifier or "\\" in identifier:
        raise KbError(f"{WHO}: pending observation not found: {identifier}")

    pending_matches = [
        filename
        for filename in sorted(pending_names)
        if identifier == filename or identifier == Path(filename).stem
    ]
    archived_names = _archived_observation_names(root, identifier)
    archived_matches = [
        filename
        for filename in archived_names
        if identifier == filename or identifier == Path(filename).stem
    ]
    archived_pending_matches = sorted(set(pending_matches) & set(archived_matches))
    if archived_pending_matches:
        raise KbError(
            f"{WHO}: observation is not pending: {ARCHIVED}/{archived_pending_matches[0]}"
        )
    if len(pending_matches) + len(archived_matches) > 1:
        candidates = [
            *(f"{PENDING}/{filename}" for filename in pending_matches),
            *(f"{ARCHIVED}/{filename}" for filename in archived_matches),
        ]
        raise KbError(f"{WHO}: ambiguous observation {identifier!r}: " + ", ".join(candidates))
    if pending_matches:
        return pending_matches[0]
    if archived_matches:
        raise KbError(f"{WHO}: observation is not pending: {ARCHIVED}/{archived_matches[0]}")
    raise KbError(f"{WHO}: pending observation not found: {identifier}")


def _valid_observation_filename(filename: str) -> bool:
    """Whether the identifier names one direct Markdown observation file."""
    try:
        curation.validate_filename(filename)
    except curation.StateError:
        return False
    return True


def _archived_observation_names(root: Path, identifier: str) -> list[str]:
    """Find matching regular archived observations without following unrelated symlinks."""
    directory = _fixed_directory(root, ARCHIVED, create=False, optional=True)
    if directory is None:
        return []
    names: list[str] = []
    for path in sorted(directory.iterdir()):
        if not path.name.endswith(".md") or identifier not in {path.name, Path(path.name).stem}:
            continue
        if path.is_symlink():
            raise KbError(f"{WHO}: unsafe symlink: {ARCHIVED}/{path.name}")
        if path.is_file():
            names.append(path.name)
    return names


def _save_new_batch(root: Path, git_directory: Path, batch: curation.Batch) -> None:
    directory = _fixed_directory(root, BATCHES, create=True)
    assert directory is not None
    target = directory / f"{batch.id}.json"
    if target.exists() or target.is_symlink():
        raise KbError(f"{WHO}: batch manifest already exists: {target.name}")
    _publish_manifest(git_directory, target, curation.render_batch(batch))
    try:
        upstream = _tracking_commit(root)
        curation_refs.write(root, batch.id, base=batch.base_commit, upstream=upstream)
        branch = _branch(root)
        if branch is not None and _has_origin(root):
            reflog = _tracking_reflog(root, branch) if upstream is not None else []
            # Record the position within the current second as Git logs whole seconds.
            epoch = reflog[0][1] if reflog else 0
            count = sum(timestamp == epoch for _, timestamp in reflog)
            curation_refs.write_data(root, batch.id, "tracking", f"{epoch} {count}")
    except BaseException:
        target.unlink(missing_ok=True)
        curation_refs.delete(root, batch.id)
        raise


def _tracking_commit(root: Path) -> str | None:
    """Read the current branch's already-fetched origin ref without fetching."""
    branch = _branch(root)
    if branch is None or not _has_origin(root):
        return None
    tracking_ref = f"refs/remotes/origin/{branch}"
    exists = git.run(root, "show-ref", "--verify", "--quiet", tracking_ref, optional_locks=False)
    if exists.returncode != 0:
        return None
    return _git_output(
        root, "rev-parse", "--verify", tracking_ref, message="cannot read upstream"
    ).strip()


def _refuse_unpublished_batch(root: Path, *, open_run: str | None = None) -> None:
    """Refuse another batch commit that is not present in the tracking branch."""
    branch = _branch(root)
    if branch is None:
        return
    unpublished = curate_conflicts.unpublished_batch(root, branch, who=WHO)
    if unpublished is not None:
        hint = f"run: kb curate finish {unpublished}"
        if open_run is not None:
            hint = f"run: kb curate finish {open_run} --no-push, then {hint}"
        raise KbError(f"{WHO}: batch {unpublished} is committed locally but unpublished; {hint}")


def _page_batch_scope(batch: curation.Batch, root: Path) -> str:
    label = f"Page batch: {batch.title}" if batch.title else "Page batch"
    existing_pages = {page for page in batch.pages if articles.page_path(root, page, WHO).is_file()}
    documents = [corpus.read_document(root, page) for page in batch.pages if page in existing_pages]
    stale_dates = {page.path: page.dates for page in lint.stale_pages(documents, len(batch.pages))}
    lines = [label]
    for page in batch.pages:
        lines.append(f"  {page}")
        if page not in existing_pages:
            lines.append("    No longer present (moved or removed)")
            continue
        lines.extend(
            f"    {entry.locator} | {entry.heading} | as of {entry.date}"
            for entry in stale_dates.get(page, ())
        )
    return "\n".join(lines)


def _synchronize(root: Path, git_directory: Path) -> None:
    """Recover, harvest when configured, then integrate with origin under the caller's lock.

    Sync lines go to stdout and warnings to stderr. Raises KbError, and no batch is created,
    when the tree is not clean or a remote step fails.
    """
    configuration = config_file(os.environ, sys.platform, Path.home())
    harvest_since = config.read_harvest_since(configuration)
    host = observation.short_host(socket.gethostname())
    warnings, errors, _ = sync_command.recover_and_harvest(
        root, git_directory, os.environ, host, dates.now(os.environ), harvest_since
    )
    for warning in warnings:
        sys.stderr.write(f"sync: warning: {warning}\n")
    for message in errors:
        sys.stderr.write(f"{message}\n")
    dirty = remote.dirty_paths(root)
    if dirty:
        raise KbError(
            f"{WHO}: no batch created; content repository has uncommitted changes: "
            f"{_listing(dirty)}"
        )
    status, error = remote.fetch_status(root)
    if error is not None:
        raise KbError(f"{WHO}: no batch created; {error}")
    assert status is not None
    unpublished = curate_conflicts.unpublished_batch(root, status.branch, who=WHO)
    if unpublished is not None:
        raise KbError(
            f"{WHO}: no batch created; batch {unpublished} is committed locally but unpublished; "
            f"refusing to start; run: kb curate finish {unpublished}"
        )
    result = remote.integrate(root, status, push=True)
    if result.errors:
        raise KbError(f"{WHO}: no batch created; " + "; ".join(result.errors))
    if result.pulled:
        sys.stdout.write(f"Pulled: {result.pulled} commit(s)\n")
    if result.pushed:
        sys.stdout.write(f"Pushed: {result.pushed} commit(s)\n")
    if result.already_in_sync:
        sys.stdout.write("Already in sync.\n")


def head_commit(root: Path) -> str:
    """The full identifier of HEAD, read without changing the repository."""
    result = git.run(root, "rev-parse", "--verify", "--quiet", "HEAD", optional_locks=False)
    commit = result.stdout.strip()
    if result.returncode != 0 or not curation.is_commit_id(commit):
        raise KbError(f"{WHO}: cannot read HEAD")
    return commit


def _finish_command(words: Sequence[str]) -> int:
    parsed = args.parse(FINISH_SPEC, words)
    if parsed.help:
        sys.stdout.write(FINISH_SPEC.help_text())
        return 0
    if len(parsed.words) > 1:
        raise FINISH_SPEC.usage_error()
    no_push = "--no-push" in parsed.switches
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise FINISH_SPEC.usage_error() from None

    try:
        context = load(os.environ, sys.platform, Path.home())
        git_directory = lock.git_dir(context.root, WHO)
        backend = lock.default_backend(sys.platform)
        with lock.write_lock(git_directory, wait, backend):
            root = context.root
            run_id = parsed.words[0] if parsed.words else has_open_batch(root)
            if run_id is None:
                raise FINISH_SPEC.usage_error()
            return _finish(root, git_directory, run_id, no_push=no_push)
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except curation.StateError as error:
        raise KbError(f"{WHO}: {error}") from error
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error


def _rebase_command(words: Sequence[str]) -> int:
    """Rebase a reviewed batch commit onto the exact commit named by the curator."""
    parsed = args.parse(REBASE_SPEC, words)
    if parsed.help:
        sys.stdout.write(REBASE_SPEC.help_text())
        return 0
    if len(parsed.words) != 2 or not curation.is_commit_id(parsed.words[1]):
        raise REBASE_SPEC.usage_error()
    reviewed_sha = parsed.words[1]
    keep_words = parsed.repeated.get("--keep", [])
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise REBASE_SPEC.usage_error() from None

    try:
        context = load(os.environ, sys.platform, Path.home())
        root = context.root
        git_directory = lock.git_dir(root, WHO)
        backend = lock.default_backend(sys.platform)
        with lock.write_lock(git_directory, wait, backend):
            batch = _read_batch(root, parsed.words[0])
            if not curation.is_settled(batch):
                raise KbError(f"{WHO}: batch has pending work; run: kb curate status {batch.id}")
            branch = _branch(root)
            if branch is None:
                raise KbError(f"{WHO}: HEAD is detached; check out a branch before rebasing")
            committed = _committed_batch(root, batch)
            if committed is not None and _is_published(root, committed, branch):
                if not _has_origin(root):
                    curation_refs.delete(root, batch.id)
                raise KbError(f"{WHO}: batch is already published: {committed}")
            if _rebase_in_progress(root):
                raise KbError(
                    f"{WHO}: a rebase is in progress; run git rebase --continue or --abort"
                )
            if committed is None:
                _require_index_clean(root)
            else:
                require_clean_tree(root)
            previous_tracking = _tracking_commit(root)
            upstream_status = _fetch_rebase_upstream(root)
            upstream_sha = upstream_status.upstream_commit if upstream_status is not None else None
            unpublished = curate_conflicts.unpublished_batches(
                root, branch, who=WHO, upstream_sha=upstream_sha
            )
            run_ids = tuple(dict.fromkeys((*unpublished, batch.id)))
            history = (
                _upstream_history(root, upstream_status, previous_tracking, run_ids, unpublished)
                if upstream_status is not None
                else UpstreamHistory()
            )
            _require_commit_id(root, reviewed_sha)
            keeps: dict[str, str] = {}
            keep_tip = None
            if upstream_status is not None:
                assert upstream_sha is not None
                if history.rewritten:
                    if reviewed_sha != upstream_sha:
                        raise KbError(
                            _rewrite_refusal(root, batch.id, upstream_status, history, unpublished)
                        )
                    keep_tip = curate_rewrite.replayed_keep_tip(
                        root, batch.id, reviewed_sha, keep_words, unpublished
                    )
                    if keep_tip is None:
                        keeps = curate_rewrite.resolve_keeps(root, keep_words)
                        _validate_keeps(
                            set(keeps.values()), history.outgoing, unpublished, reviewed_sha
                        )
                    if batch.id in history.formerly_published:
                        raise KbError(
                            f"{WHO}: batch {batch.id} was already published before the rewrite"
                        )
                    unpublished = {
                        run_id: commit_id
                        for run_id, commit_id in unpublished.items()
                        if run_id not in history.formerly_published
                    }
                    run_ids = tuple(dict.fromkeys((*unpublished, batch.id)))
                elif keep_words:
                    raise KbError(f"{WHO}: --keep is unnecessary without an upstream rewrite")
                errors = []
                for run_id in run_ids:
                    batch_commit = unpublished.get(run_id, committed)
                    changes = (
                        _committed_page_changes(root, batch_commit)
                        if batch_commit is not None
                        else _publication_changes(root, batch)
                    )
                    try:
                        curate_conflicts.refuse_overlaps(
                            root,
                            reviewed_sha,
                            changes,
                            run_id=batch.id,
                            batch_commit=batch_commit,
                            upstream_sha=upstream_sha,
                            upstream_name=f"origin/{upstream_status.branch}",
                            check_local=False,
                        )
                    except curate_conflicts.OverlapError as error:
                        errors.append(str(error))
                if errors:
                    raise KbError("\n".join(errors))
                if (
                    committed is not None
                    and not history.rewritten
                    and all(
                        curation_refs.read(root, run_id, "base") == reviewed_sha
                        and curation_refs.read(root, run_id, "upstream") == upstream_sha
                        for run_id in run_ids
                    )
                    and _is_ancestor(root, reviewed_sha, "HEAD")
                ):
                    sys.stdout.write(f"Batch base already recorded: {reviewed_sha}\n")
                    return 0

            if keep_words and upstream_status is None:
                raise KbError(f"{WHO}: --keep is unnecessary without an upstream rewrite")
            if committed is None:
                _finish(root, git_directory, batch.id, no_push=True, reviewed_rebase=True)
                committed = _committed_batch(root, batch)
                if committed is None:
                    raise KbError(f"{WHO}: batch commit was not created; run finish again")
                unpublished[batch.id] = committed

            if keep_tip is None:
                if history.rewritten:
                    rebased = curate_rewrite.replay(
                        root, git_directory, batch.id, reviewed_sha, keeps, unpublished
                    )
                else:
                    rebase_args = _reviewed_rebase_args(root, reviewed_sha, history.recorded)
                    rebased = git.run(root, "-c", "rebase.autoStash=false", "rebase", *rebase_args)
                _check_review_rebase(root, batch, reviewed_sha, keep_words, rebased)
                if history.rewritten:
                    assert upstream_status is not None
                    replayed_batches = curate_conflicts.unpublished_batches(
                        root, branch, who=WHO, upstream_sha=reviewed_sha
                    )
                    keep_tip = curate_rewrite.replayed_keep_tip(
                        root, batch.id, reviewed_sha, keep_words, replayed_batches
                    )
                    if keep_tip is None:
                        raise KbError(
                            f"{WHO}: the completed rebase does not match the selected batches"
                        )

            _record_review_refs(root, run_ids, reviewed_sha, upstream_sha, keep_tip=keep_tip)
            curation_refs.delete(root, batch.id, ("pending", "replayed"))
            if upstream_sha is None:
                sys.stdout.write(f"Rebased locally onto: {reviewed_sha}\n")
            else:
                sys.stdout.write(f"Batch base: {reviewed_sha}\nRun: kb curate finish {batch.id}\n")
            return 0
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except curation.StateError as error:
        raise KbError(f"{WHO}: {error}") from error
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error


def _validate_keeps(
    keeps: set[str], outgoing: tuple[str, ...], batches: dict[str, str], tip: str
) -> None:
    for kept_commit in sorted(keeps):
        if kept_commit not in outgoing:
            raise KbError(f"{WHO}: --keep commit {kept_commit} is outside {tip}..HEAD")
        if kept_commit in batches.values():
            raise KbError(
                f"{WHO}: --keep commit {kept_commit} is a batch commit and is already selected"
            )


def _check_review_rebase(
    root: Path,
    batch: curation.Batch,
    tip: str,
    keep_words: Sequence[str],
    result: subprocess.CompletedProcess[str],
) -> None:
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n") or result.stdout.rstrip("\n")
        if _rebase_in_progress(root):
            options = "".join(f" --keep {shlex.quote(commit)}" for commit in keep_words)
            raise KbError(
                f"{WHO}: rebase onto {tip} stopped; resolve files, run "
                f"git add PATH... and git rebase --continue, then rerun: "
                f"kb curate rebase {batch.id} {tip}{options}" + (f"\n{detail}" if detail else "")
            )
        raise KbError(
            f"{WHO}: git rebase onto {tip} failed; no rebase started"
            + (f"\n{detail}" if detail else "")
        )
    if not _is_ancestor(root, tip, "HEAD"):
        raise KbError(f"{WHO}: reviewed commit {tip} is not an ancestor of HEAD after rebase")
    if _committed_batch(root, batch) is None:
        raise KbError(f"{WHO}: batch commit was not found after rebase")


def _fetch_rebase_upstream(root: Path) -> remote.RemoteStatus | None:
    """Fetch origin before checking whether it advanced past the reviewed commit."""
    if not _has_origin(root):
        return None
    remote_status, error = remote.fetch_status(root)
    if error is not None:
        raise KbError(f"{WHO}: cannot rebase batch: {error}")
    assert remote_status is not None
    return remote_status


def _reviewed_rebase_args(root: Path, reviewed_sha: str, upstream: str | None) -> tuple[str, ...]:
    """Exclude the previous upstream history from the commits to replay."""
    if upstream is not None and not _is_ancestor(root, reviewed_sha, "HEAD"):
        common = git.run(root, "merge-base", upstream, "HEAD", optional_locks=False)
        if common.returncode == 0:
            return "--onto", reviewed_sha, upstream
    return (reviewed_sha,)


def _record_review_refs(
    root: Path,
    run_ids: Sequence[str],
    reviewed_sha: str,
    upstream: str | None,
    *,
    keep_tip: str | None,
) -> None:
    """Record the reviewed base and the fetched upstream for each checked batch."""
    for run_id in run_ids:
        if upstream is None:
            curation_refs.delete(root, run_id)
        else:
            curation_refs.write(
                root,
                run_id,
                base=reviewed_sha,
                upstream=upstream,
                reviewed=reviewed_sha if keep_tip is not None else None,
                keep=keep_tip,
            )


def _rebase_in_progress(root: Path) -> bool:
    """Whether Git left a rebase state directory in the current worktree."""
    for name in ("rebase-merge", "rebase-apply"):
        result = git.run(root, "rev-parse", "--git-path", name, optional_locks=False)
        if result.returncode == 0:
            path = Path(result.stdout.strip())
            if not path.is_absolute():
                path = root / path
            if path.exists():
                return True
    return False


def _finish(
    root: Path,
    git_directory: Path,
    run_id: str,
    *,
    no_push: bool,
    reviewed_rebase: bool = False,
) -> int:
    """Refuse unsafe states, then commit the publication set once and publish it."""
    if _rebase_in_progress(root):
        raise KbError(
            f"{WHO}: a rebase is in progress; resolve conflicts, then run git rebase --continue, "
            "or run git rebase --abort"
        )
    batch = _read_batch(root, run_id)
    for member in batch.members:
        if member.status == "archiving":
            resume = shlex.join(_completion_words(batch.id, member))
            raise KbError(f"{WHO}: archive is interrupted for {member.filename}; resume: {resume}")
    if not curation.is_settled(batch):
        raise KbError(f"{WHO}: batch has pending work; run: kb curate status {batch.id}")
    branch = _branch(root)
    if branch is None:
        raise KbError(f"{WHO}: HEAD is detached; check out a branch before finishing")
    has_origin = _has_origin(root)
    no_origin_refusal = not no_push and not has_origin and not batch.pages
    if not no_push and not has_origin and batch.pages:
        no_push = True
    committed = _committed_batch(root, batch)
    if committed is None and not no_push:
        _refuse_unpublished_batch(root, open_run=run_id)
    if committed is not None:
        if no_push and _is_published(root, committed, branch):
            curation_refs.delete(root, run_id)
            sys.stdout.write(f"Already published: {committed}\n")
            return 0
        require_clean_tree(root)
        batch_changes = _committed_page_changes(root, committed)
        remote_status, fetch_error, run_ids = _publication_preflight(
            root,
            batch,
            batch_changes,
            no_push=no_push,
            batch_commit=committed,
            skip_overlaps=reviewed_rebase,
        )
        if no_origin_refusal:
            raise KbError(f"{WHO}: no origin remote; use --no-push to commit locally")
        if fetch_error is not None:
            return _defer_publication(committed, batch.id, fetch_error, new_commit=False)
        return _resume_publication(
            root,
            committed,
            branch,
            run_ids,
            no_push=no_push,
            remote_status=remote_status,
        )
    _require_index_clean(root)
    batch = _require_completed_members(root, git_directory, batch)
    changes = _publication_changes(root, batch)
    remote_status, fetch_error, run_ids = _publication_preflight(
        root,
        batch,
        changes,
        no_push=no_push,
        skip_overlaps=reviewed_rebase,
    )
    if no_origin_refusal:
        raise KbError(f"{WHO}: no origin remote; use --no-push to commit locally")
    manifest = f"{BATCHES}/{batch.id}.json"
    if batch.pages and all(change.path == manifest for change in changes):
        batch_path(root, batch.id).unlink()
        curation_refs.delete(root, batch.id)
        sys.stdout.write(f"Closed batch {batch.id} with nothing to publish.\n")
        return 0
    commit = commit_set(
        root,
        git_directory,
        [change.path for change in changes],
        "publication",
        lambda staged: _publication_message(root, batch, staged),
    )
    if no_push:
        if not has_origin:
            curation_refs.delete(root, batch.id)
            sys.stdout.write(f"Commit: {commit}\nPublished locally; no origin configured\n")
        else:
            sys.stdout.write(f"Commit: {commit}\nCommitted locally; not published\n")
        return 0
    if fetch_error is not None:
        return _defer_publication(commit, batch.id, fetch_error, new_commit=True)
    assert remote_status is not None
    # The checked snapshot predates this publication commit. Account for the new
    # commit without fetching again and opening a window before the guarded rebase.
    remote_status = dataclasses.replace(remote_status, ahead=remote_status.ahead + 1)
    return _publish(root, commit, branch, run_ids, new_commit=True, remote_status=remote_status)


def _publication_preflight(
    root: Path,
    batch: curation.Batch,
    changes: Sequence[publish.Change],
    *,
    no_push: bool,
    batch_commit: str | None = None,
    skip_overlaps: bool = False,
) -> tuple[remote.RemoteStatus | None, str | None, tuple[str, ...]]:
    """Check all batches the push would carry against one fetched snapshot."""
    if no_push or not _has_origin(root):
        if not skip_overlaps:
            _check_publication(root, batch, changes, batch_commit, None)
        return None, None, (batch.id,)

    previous_tracking = _tracking_commit(root)
    remote_status, error = remote.fetch_status(root)
    if error is not None:
        _check_publication(root, batch, changes, batch_commit, None)
        return None, error, (batch.id,)

    assert remote_status is not None
    upstream_sha = remote_status.upstream_commit
    assert upstream_sha is not None
    unpublished = curate_conflicts.unpublished_batches(
        root, remote_status.branch, who=WHO, upstream_sha=upstream_sha
    )
    run_ids = tuple(dict.fromkeys((*unpublished, batch.id)))
    if batch_commit is not None and remote_status.ahead == 0:
        # No local batch commit will be pushed.
        return remote_status, None, run_ids

    history = _upstream_history(root, remote_status, previous_tracking, run_ids, unpublished)
    if history.rewritten and _unapproved_commits(
        root, batch.id, upstream_sha, history, unpublished
    ):
        raise KbError(_rewrite_refusal(root, batch.id, remote_status, history, unpublished))

    errors = []
    for run_id in run_ids:
        checked_batch = batch if run_id == batch.id else _read_batch(root, run_id)
        checked_commit = unpublished.get(run_id, batch_commit)
        if checked_commit is not None and _is_ancestor(root, checked_commit, upstream_sha):
            continue
        checked_changes = (
            changes if run_id == batch.id else _committed_page_changes(root, unpublished[run_id])
        )
        try:
            _check_publication(root, checked_batch, checked_changes, checked_commit, remote_status)
        except curate_conflicts.OverlapError as overlap:
            errors.append(str(overlap))
    if errors:
        raise KbError("\n".join(errors))
    return remote_status, None, run_ids


@dataclass(frozen=True)
class UpstreamHistory:
    recorded: str | None = None
    rewritten: bool = False
    outgoing: tuple[str, ...] = ()
    formerly_published: frozenset[str] = frozenset()


def _upstream_history(
    root: Path,
    status: remote.RemoteStatus,
    previous_tracking: str | None,
    run_ids: Sequence[str],
    unpublished: dict[str, str],
) -> UpstreamHistory:
    """Detect a tracking tip lost since a batch started, even if HEAD was rebased."""
    upstream = status.upstream_commit
    assert upstream is not None
    recorded = [
        tip
        for run_id in run_ids
        if (tip := curation_refs.read(root, run_id, "upstream")) is not None
    ]
    reflog = _tracking_reflog(root, status.branch)
    tips = set(recorded)
    for run_id in run_ids:
        tips.update(_tracking_since_start(root, run_id, reflog))
        rewrite = curation_refs.read(root, run_id, "rewrite")
        if rewrite is not None:
            tips.add(rewrite)
            tips.update(
                _git_output(
                    root,
                    "reflog",
                    "show",
                    "--format=%H",
                    curation_refs.refname(run_id, "rewrite"),
                    message="cannot inspect retained tracking history",
                ).splitlines()
            )
    if previous_tracking is not None and not _is_ancestor(root, previous_tracking, upstream):
        if previous_tracking not in tips:
            # Preserve the pre-fetch tip when Git's reflog cannot supply it on retry.
            for run_id in run_ids:
                curation_refs.write(root, run_id, rewrite=previous_tracking)
        tips.add(previous_tracking)

    former = [tip for tip in sorted(tips) if not _is_ancestor(root, tip, upstream)]
    rewritten = bool(former) or any(
        curation_refs.read(root, run_id, "keep") is not None for run_id in run_ids
    )
    if (
        not rewritten
        and status.ahead
        and (not recorded or not reflog or _tracking_reflog_disabled(root))
    ):
        parent = _below_batch(root, next(iter(unpublished.values()), None))
        rewritten = not _is_ancestor(root, parent, upstream)
    return UpstreamHistory(
        recorded=recorded[0] if recorded else None,
        rewritten=rewritten,
        outgoing=curate_rewrite.outgoing(root, upstream) if rewritten else (),
        formerly_published=_formerly_published_batches(root, unpublished, former),
    )


def _formerly_published_batches(
    root: Path, unpublished: dict[str, str], former_tips: Sequence[str]
) -> frozenset[str]:
    if not unpublished or not former_tips:
        return frozenset()
    prefix = git_paths.repository_prefix(root, WHO)
    return frozenset(
        run_id
        for run_id in unpublished
        if any(
            git.run(
                root,
                "cat-file",
                "-e",
                f"{tip}:{prefix}{BATCHES}/{run_id}.json",
                optional_locks=False,
            ).returncode
            == 0
            for tip in former_tips
        )
    )


def _tracking_reflog(root: Path, branch: str) -> list[tuple[str, int]]:
    entries = _git_output(
        root,
        "reflog",
        "show",
        "--date=unix",
        "--format=%H%x09%gD",
        f"refs/remotes/origin/{branch}",
        message="cannot inspect tracking history",
    )
    return [
        (line.split("\t", 1)[0], int(line.rsplit("@{", 1)[1][:-1])) for line in entries.splitlines()
    ]


def _tracking_since_start(root: Path, run_id: str, reflog: list[tuple[str, int]]) -> set[str]:
    cursor = curation_refs.read_data(root, run_id, "tracking")
    if cursor is None:
        # Older batches have only their manifest time and the recorded upstream.
        started = int(datetime.fromisoformat(_read_batch(root, run_id).created).timestamp())
        return {tip for tip, timestamp in reflog if timestamp >= started}
    epoch, previous_count = map(int, cursor.split())
    matching = [tip for tip, timestamp in reflog if timestamp == epoch]
    recent_count = max(0, len(matching) - previous_count)
    return {tip for tip, timestamp in reflog if timestamp > epoch} | set(matching[:recent_count])


def _tracking_reflog_disabled(root: Path) -> bool:
    configured = git.run(
        root, "config", "--type=bool-or-str", "--get", "core.logAllRefUpdates", optional_locks=False
    )
    return configured.stdout.strip() == "false"


def _below_batch(root: Path, earliest_commit: str | None) -> str:
    """Use the earliest unpublished batch parent, or HEAD before the batch commit."""
    return (
        curate_conflicts.commit_parent(root, earliest_commit)
        if earliest_commit is not None
        else head_commit(root)
    )


def _unapproved_commits(
    root: Path, run_id: str, tip: str, history: UpstreamHistory, unpublished: dict[str, str]
) -> tuple[str, ...]:
    allowed = {
        commit_id
        for batch_id, commit_id in unpublished.items()
        if batch_id not in history.formerly_published
    } | curate_rewrite.kept(root, run_id, tip)
    return tuple(commit for commit in history.outgoing if commit not in allowed)


def _rewrite_refusal(
    root: Path,
    run_id: str,
    status: remote.RemoteStatus,
    history: UpstreamHistory,
    unpublished: dict[str, str],
) -> str:
    tip = status.upstream_commit
    assert tip is not None
    commits = _unapproved_commits(root, run_id, tip, history, unpublished)
    lines = [
        f"{WHO}: upstream history for origin/{status.branch} was rewritten; "
        f"checked commit {tip} cannot be reconciled automatically.",
    ]
    if commits:
        lines.append("Review these outgoing commits with git show COMMIT:")
        lines.extend(curate_rewrite.describe(root, commits))
    lines.append(f"Run: kb curate rebase {run_id} {tip} [--keep COMMIT ...]")
    return "\n".join(lines)


def _committed_page_changes(root: Path, commit: str) -> tuple[publish.Change, ...]:
    return curate_conflicts.page_changes(root, curate_conflicts.commit_parent(root, commit), commit)


def _check_publication(
    root: Path,
    batch: curation.Batch,
    changes: Sequence[publish.Change],
    commit: str | None,
    status: remote.RemoteStatus | None,
) -> None:
    base = _finish_base(root, batch)
    upstream = status.upstream_commit if status is not None else None
    try:
        curate_conflicts.refuse_overlaps(
            root,
            base,
            changes,
            run_id=batch.id,
            batch_commit=commit,
            upstream_sha=upstream,
            upstream_name=f"origin/{status.branch}" if status is not None else None,
            creation_base=batch.base_commit,
        )
    except curate_conflicts.OverlapError:
        if upstream is not None:
            curation_refs.write(root, batch.id, base=base, upstream=upstream)
        raise


def _finish_base(root: Path, batch: curation.Batch) -> str | None:
    """Use the batch ref when HEAD contains it, or fall back to the creation commit."""
    reviewed_base = curation_refs.read(root, batch.id, "base")
    if reviewed_base is not None and _is_ancestor(root, reviewed_base, "HEAD"):
        return reviewed_base
    return batch.base_commit


def _publication_message(
    root: Path, batch: curation.Batch, changes: Sequence[publish.Change]
) -> str:
    """Validate the exact staged snapshot before preparing the publication commit."""
    content = snapshot.read_index(root)
    verdict = publish.validate(
        root, changes, content=content, baseline=snapshot.read_head(root, WHO)
    )
    for finding in verdict.warnings:
        sys.stdout.write(f"{finding}\n")
    if verdict.blocking:
        lines = [f"{WHO}: validation refused publication; nothing was written"]
        lines.extend(f"  {finding}" for finding in verdict.blocking)
        raise KbError("\n".join(lines))
    for line in verdict.preexisting_lines():
        sys.stdout.write(f"{line}\n")
    return publish.render_message(batch.id, batch, changes, content)


def _require_commit_id(root: Path, commit_id: str) -> None:
    """Require the curator-supplied full commit ID to name a commit in this repository."""
    if not git.commit_exists(root, commit_id):
        raise KbError(f"{WHO}: reviewed commit is unavailable: {commit_id}")


def _require_completed_members(
    root: Path, git_directory: Path, batch: curation.Batch
) -> curation.Batch:
    """Recheck completed archives and recorded destinations before staging a new commit.

    A destination section whose number changed but whose heading is still unique in its
    article is renumbered in the manifest, and the change is reported.
    """
    updated = batch
    for member in batch.members:
        if member.status != "complete":
            continue
        if _member_file_exists(root, PENDING, member.filename):
            raise KbError(
                f"{WHO}: completed member {member.filename} still has a pending copy; inspect manually"
            )
        if not _matches_snapshot(root, ARCHIVED, member, archive=True):
            raise KbError(
                f"{WHO}: completed archive {member.filename} is missing or changed; inspect manually"
            )
        if member.disposition in {"incorporated", "duplicate"}:
            destinations = _requested_destinations(
                root,
                [item.locator for item in member.destinations],
                member.disposition,
                member.reason,
            )
            if destinations == member.destinations:
                continue
            renumbered = _renumbered_destinations(root, member)
            if renumbered is None:
                raise KbError(
                    f"{WHO}: a destination heading changed for {member.filename}; correct it "
                    f"with: kb curate amend {batch.id} {member.filename} LOCATOR..."
                )
            for old, new in zip(member.destinations, renumbered, strict=True):
                if old.locator != new.locator:
                    sys.stdout.write(
                        f"Renumbered destination: {member.filename}: {old.locator} -> "
                        f"{new.locator} | {new.heading}\n"
                    )
            updated = curation.replace_member(
                updated, dataclasses.replace(member, destinations=renumbered)
            )
    if updated != batch:
        _replace_manifest(git_directory, batch_path(root, batch.id), updated)
    return updated


def _renumbered_destinations(
    root: Path, member: curation.Member
) -> tuple[curation.Destination, ...] | None:
    """Destinations re-resolved by recorded heading, or None when one cannot be found once."""
    result: list[curation.Destination] = []
    for destination in member.destinations:
        locator = locators.parse_locator(destination.locator)
        fragment = locator.fragment
        if fragment is None or locators.NUMBERED.fullmatch(fragment) is None:
            current = _requested_destinations(
                root, [destination.locator], cast(curation.Disposition, member.disposition), None
            )
            if current != (destination,):
                return None
            result.append(destination)
            continue
        if not (root / locator.path).is_file():
            return None
        document = corpus.read_document(root, locator.path)
        level = 2 if "." not in fragment else 3
        matches = [
            item
            for item in document.sections
            if item.heading == destination.heading and item.level == level
        ]
        if len(matches) != 1:
            return None
        result.append(curation.Destination(f"{locator.path}#{matches[0].key}", destination.heading))
    return tuple(result)


def _resume_publication(
    root: Path,
    commit: str,
    branch: str,
    run_ids: tuple[str, ...],
    *,
    no_push: bool,
    remote_status: remote.RemoteStatus | None = None,
) -> int:
    """Publish a batch commit that already exists, without making another commit."""
    if not no_push:
        assert remote_status is not None
        return _publish(root, commit, branch, run_ids, remote_status=remote_status)
    if _is_published(root, commit, branch):
        curation_refs.delete(root, run_ids[0])
        sys.stdout.write(f"Already published: {commit}\n")
    else:
        sys.stdout.write(f"Commit: {commit}\nCommitted locally; not published\n")
    return 0


def _defer_publication(commit: str, run_id: str, error: str, *, new_commit: bool) -> int:
    """Leave the batch commit local when a failed fetch prevents the upstream check."""
    if new_commit:
        sys.stdout.write(f"Commit: {commit}\n")
    sys.stderr.write(f"{error}\n")
    sys.stderr.write(
        f"{WHO}: Committed locally; not published. Resolve the cause, then run: "
        f"kb curate finish {run_id}\n"
    )
    return 1


def _publish(
    root: Path,
    commit: str,
    branch: str,
    run_ids: tuple[str, ...],
    *,
    new_commit: bool = False,
    remote_status: remote.RemoteStatus,
) -> int:
    """Rebase and push a checked remote snapshot, then report whether origin has the commit.

    A rebase rewrites the batch commit, so the reported commit is read again after one.
    new_commit prints the commit that finish just made, whatever the push outcome.
    """
    if (
        not new_commit
        and remote_status is not None
        and remote_status.ahead == 0
        and remote_status.behind == 0
        and _is_published(root, commit, branch)
    ):
        for run_id in run_ids:
            curation_refs.delete(root, run_id)
        sys.stdout.write(f"Already published: {commit}\n")
        return 0

    kept_count = 0
    if remote_status.behind and remote_status.upstream_commit is not None:
        upstream = remote_status.upstream_commit
        approved = set().union(*(curate_rewrite.kept(root, run_id, upstream) for run_id in run_ids))
        if approved:
            kept_count = len(approved.intersection(curate_rewrite.outgoing(root, upstream)))

    def record_rebase(upstream: str) -> None:
        kept_tip = None
        if kept_count:
            # A reviewed replay puts the kept commits first and retains empty picks.
            kept_tip = curate_rewrite.outgoing(root, upstream)[kept_count - 1]
        for run_id in run_ids:
            curation_refs.write(
                root,
                run_id,
                base=upstream,
                upstream=upstream,
                reviewed=upstream if kept_tip is not None else None,
                keep=kept_tip,
            )

    result = remote.integrate(
        root,
        remote_status,
        push=True,
        after_rebase=record_rebase,
        require_unchanged=True,
        rebase_options=(
            (
                "--merge",
                "--no-rebase-merges",
                "--no-update-refs",
                "--reapply-cherry-picks",
                "--empty=keep",
            )
            if kept_count
            else ()
        ),
    )
    if result.pulled:
        commit = _git_output(
            root, "rev-parse", "--verify", "HEAD", message="cannot read HEAD"
        ).strip()
    if result.errors:
        messages = list(result.errors)
        conflict = any("rebase onto" in message for message in messages)
        if new_commit:
            sys.stdout.write(f"Commit: {commit}\n")
        for message in messages:
            sys.stderr.write(f"{message}\n")
        hint = "Resolve the conflict" if conflict else "Resolve the cause"
        sys.stderr.write(
            f"{WHO}: Committed locally; not published. {hint}, then run: "
            f"kb curate finish {run_ids[0]}\n"
        )
        return 1
    if new_commit:
        sys.stdout.write(f"Commit: {commit}\n")
    published = head_commit(root)
    for run_id in run_ids:
        curation_refs.delete(root, run_id)
    if result.pushed:
        sys.stdout.write(f"Published: origin/{branch}\n")
    else:
        sys.stdout.write(f"Already published: {published}\n")
    return 0


def _publication_changes(root: Path, batch: curation.Batch) -> list[publish.Change]:
    """The worktree changes that finish publishes. Anything else in the worktree refuses it."""
    manifest = f"{BATCHES}/{batch.id}.json"
    archives = {
        f"{ARCHIVED}/{member.filename}" for member in batch.members if member.status == "complete"
    }
    removable = {
        f"{PENDING}/{member.filename}"
        for member in batch.members
        if member.status in {"complete", "dropped"}
    }
    changes: list[publish.Change] = []
    refused: list[str] = []
    for entry in _worktree_entries(root):
        paths = [(_change_status(entry.code), entry.path)]
        if entry.old_path is not None:
            # Finish stages both sides explicitly; Git detects the staged rename later.
            paths = [("A", entry.path)]
            if "R" in entry.code:
                paths.append(("D", entry.old_path))
        for status, path in paths:
            if batch.pages and path != manifest:
                in_page_scope = articles.is_page_path(path) and (
                    path in batch.pages or status == "A"
                )
                in_source_scope = path.startswith(f"{publish.SOURCES}/")
                if in_page_scope or in_source_scope or (status == "M" and path in batch.questions):
                    changes.append(publish.Change(status, path))
                else:
                    refused.append(path)
            elif publish.is_published(path) or path == manifest or path in archives:
                changes.append(publish.Change(status, path))
            elif path in removable and status == "D":
                changes.append(publish.Change("D", path))
            else:
                refused.append(path)
    if refused:
        raise KbError(f"{WHO}: uncommitted changes outside the batch: {_listing(refused)}")
    return sorted(changes, key=lambda change: change.path)


def _worktree_entries(root: Path) -> list[git_status.Entry]:
    """Status records with both rename paths converted to content-relative names."""
    output = _git_output(
        root,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        message="cannot inspect Git status",
    )
    prefix = git_paths.repository_prefix(root, WHO)
    return [
        git_status.Entry(
            entry.code,
            git_paths.to_content_path(entry.path, prefix),
            None if entry.old_path is None else git_paths.to_content_path(entry.old_path, prefix),
        )
        for entry in git_status.parse_porcelain(output, command=WHO)
    ]


def _change_status(code: str) -> str:
    """Git's status letter for a two-letter porcelain code from the worktree."""
    if code == "??":
        return "A"
    if "D" in code:
        return "D"
    if "T" in code:
        return "T"
    if "A" in code:
        return "A"
    return "M"


def commit_set(
    root: Path,
    git_directory: Path,
    paths: Sequence[str],
    name: str,
    render: Callable[[Sequence[publish.Change]], str],
) -> str:
    """Stage exactly these paths, commit them, and reconcile every failure before success.

    name labels the set in errors, such as "publication". render builds the message from the
    staged changes, where Git detects renames that the worktree status reports as a deletion
    and an addition. Returns the new HEAD.
    """
    unstage_failed = f"{WHO}: cannot unstage the {name} set; inspect Git status"
    previous_head = head_commit(root)
    pathspec = _write_scratch_file(git_directory, _nul_terminated(paths))
    text: Path | None = None
    commit_attempted = False
    expected_tree = ""
    subject = ""
    reported: str | None = None
    try:
        staged = git.run(
            root,
            "--literal-pathspecs",
            "add",
            "--all",
            f"--pathspec-from-file={pathspec}",
            "--pathspec-file-nul",
            optional_locks=False,
        )
        if staged.returncode != 0:
            detail = staged.stderr.rstrip("\n")
            raise KbError(f"{WHO}: cannot stage the {name} set: {detail}")
        names = _git_output(
            root,
            "diff",
            "--cached",
            "--name-only",
            "--no-renames",
            "-z",
            message="cannot read the staged set",
        ).split("\0")
        prefix = git_paths.repository_prefix(root, WHO)
        staged_names = {git_paths.to_content_path(name, prefix) for name in names if name}
        if staged_names != set(paths):
            extra = sorted(staged_names - set(paths))
            missing = sorted(set(paths) - staged_names)
            raise KbError(
                f"{WHO}: staged set differs from the {name} set (extra: {extra}; "
                f"missing: {missing}); nothing committed"
            )
        staged_changes = [
            publish.Change(
                change.status,
                git_paths.to_content_path(change.path, prefix),
                None
                if change.old_path is None
                else git_paths.to_content_path(change.old_path, prefix),
            )
            for change in publish.parse_name_status(
                _git_output(
                    root,
                    "diff",
                    "--cached",
                    "--name-status",
                    "-M",
                    "-z",
                    "--no-ext-diff",
                    message="cannot read the staged set",
                )
            )
        ]
        message = render(staged_changes)
        subject = message.splitlines()[0]
        _scan_message(git_directory, message)
        text = _write_scratch_file(git_directory, message.encode("utf-8"))
        expected_tree = _git_output(
            root, "write-tree", message=f"cannot snapshot the staged {name} set"
        ).strip()
        commit_attempted = True
        commit_result = git.run(root, "commit", "-q", "-F", str(text), optional_locks=False)
        if commit_result.returncode != 0:
            reported = (commit_result.stderr or commit_result.stdout).rstrip("\n")
            raise KbError(f"{WHO}: commit failed: {reported}")
        return head_commit(root)
    except BaseException as error:
        if commit_attempted:
            inspection = commit.inspect(
                lambda: commit.prove_tree(
                    root,
                    commit.identify(
                        root,
                        previous_head,
                        subject,
                        allow_unborn=False,
                        optional_locks=False,
                        commit_name=f"this {name} commit",
                        head_fallback="cannot inspect HEAD",
                    ),
                    expected_tree,
                )
            )
            if inspection.outcome == "committed":
                if reported is not None:
                    assert inspection.head is not None
                    sys.stderr.write(f"{WHO}: warning: {commit.committed_with_error(reported)}\n")
                    return inspection.head
                raise
            if inspection.outcome == "unknown":
                message = commit.uncertain_message(
                    WHO, _listing(paths), f"{name} files and index", inspection.detail
                )
                raise KbError(message) from error
        try:
            unstage_error = commit.unstage(root, paths, method="reset", optional_locks=False)
        except BaseException as rollback_error:
            detail = str(rollback_error) or "cleanup was interrupted"
            raise KbError(f"{unstage_failed}: {detail}; original failure: {error}") from (
                rollback_error
            )
        if unstage_error is not None:
            raise KbError(
                f"{unstage_failed}: {unstage_error}; original failure: {error}"
            ) from error
        raise
    finally:
        pathspec.unlink(missing_ok=True)
        if text is not None:
            text.unlink(missing_ok=True)


def _scan_message(git_directory: Path, message: str, *, supplied: bool = False) -> None:
    """Scan a rendered commit message or the user-supplied text that will go into it."""
    found = secrets.findings(scratch.shared_directory(git_directory, WHO), message)
    if found:
        kinds = ", ".join(sorted({kind for kind, _ in found}))
        if supplied:
            raise KbError(f"{WHO}: possible secret in the page batch scope or title ({kinds})")
        raise KbError(f"{WHO}: the commit message matched a secret check ({kinds}); internal error")


def _require_index_clean(root: Path) -> None:
    output = _git_output(
        root, "diff", "--cached", "--name-only", "-z", message="cannot read the index"
    )
    prefix = git_paths.repository_prefix(root, WHO)
    staged = [git_paths.to_content_path(name, prefix) for name in output.split("\0") if name]
    if staged:
        raise KbError(
            f"{WHO}: the index has staged changes: {_listing(staged)}; commit or unstage them first"
        )


def _committed_batch(root: Path, batch: curation.Batch) -> str | None:
    """The commit that added this batch's manifest, searched since its base when it is an ancestor.

    Returns None when no such commit exists, or when Git cannot answer, as in a repository
    without history. Status uses this read-only query too.
    """
    relative = f"{BATCHES}/{batch.id}.json"
    revision = "HEAD"
    if (
        batch.base_commit is not None
        and git.commit_exists(root, batch.base_commit)
        and _is_ancestor(root, batch.base_commit, "HEAD")
    ):
        revision = f"{batch.base_commit}..HEAD"
    result = git.run(
        root,
        "log",
        "--diff-filter=A",
        "--format=%H",
        revision,
        "--",
        relative,
        optional_locks=False,
    )
    if result.returncode != 0:
        return None
    found = result.stdout.split()
    return found[0] if found else None


def _publication_line(root: Path, batch: curation.Batch) -> str:
    """Whether a settled batch is unpublished, committed locally, or on origin."""
    commit = _committed_batch(root, batch)
    if commit is None:
        return "Batch is locally settled and unpublished."
    branch = _branch(root)
    if branch is not None and _is_published(root, commit, branch):
        return f"Batch is published as {commit}."
    return f"Committed locally; not published: {commit}. Run: kb curate finish {batch.id}"


def _branch(root: Path) -> str | None:
    result = git.run(root, "symbolic-ref", "--quiet", "--short", "HEAD", optional_locks=False)
    return result.stdout.strip() if result.returncode == 0 else None


def _has_origin(root: Path) -> bool:
    return git.run(root, "remote", "get-url", "origin", optional_locks=False).returncode == 0


def _is_published(root: Path, commit: str, branch: str) -> bool:
    """Whether origin's branch, as last fetched, contains the commit. Reads no remote."""
    if not _has_origin(root):
        return True
    tracking_ref = f"refs/remotes/origin/{branch}"
    exists = git.run(root, "show-ref", "--verify", "--quiet", tracking_ref)
    return exists.returncode == 0 and _is_ancestor(root, commit, tracking_ref)


def _listing(paths: Sequence[str]) -> str:
    shown = ", ".join(sorted(paths)[:MAX_REPORT_ITEMS])
    omitted = len(paths) - MAX_REPORT_ITEMS
    return f"{shown}, and {omitted} more" if omitted > 0 else shown


def _nul_terminated(paths: Sequence[str]) -> bytes:
    return "".join(f"{path}\0" for path in paths).encode("utf-8")


def _status(root: Path, batch: curation.Batch) -> tuple[str, int]:
    """Format progress, checking pending inputs and archives without mutations."""
    if batch.pages:
        return (
            f"Batch {batch.id}\n{_page_batch_scope(batch, root)}\n"
            f"Base commit: {batch.base_commit}\n{_publication_line(root, batch)}\n",
            0,
        )
    counts = Counter(member.status for member in batch.members)
    dispositions = Counter(
        member.disposition for member in batch.members if member.disposition is not None
    )
    destination_counts = Counter(
        destination.locator for member in batch.members for destination in member.destinations
    )
    lines = [
        f"Batch {batch.id}: {len(batch.members)} observation(s)",
        f"Synchronized: {'yes' if batch.synchronized else 'no'}",
        f"Base commit: {batch.base_commit or 'none'}",
        f"States: pending={counts['pending']}, archiving={counts['archiving']}, "
        f"complete={counts['complete']}, deferred={counts['deferred']}, dropped={counts['dropped']}",
        f"Dispositions: incorporated={dispositions['incorporated']}, "
        f"duplicate={dispositions['duplicate']}, ephemeral={dispositions['ephemeral']}",
        f"Remaining pending bytes: "
        f"{sum(member.budget_bytes for member in batch.members if member.status == 'pending')}",
    ]
    if destination_counts:
        lines.append("Destinations:")
        lines.extend(
            f"  {locator} ({count} item(s))"
            for locator, count in sorted(destination_counts.items())
        )
    else:
        lines.append("Destinations: none")

    problems: list[str] = []
    for status in ("pending", "deferred", "dropped"):
        members = [member for member in batch.members if member.status == status]
        if not members:
            continue
        lines.append(f"{status.capitalize()} work:")
        for index, member in enumerate(members):
            is_displayed = index < MAX_REPORT_ITEMS
            if is_displayed:
                detail = f" — {member.reason}" if member.reason is not None else ""
                lines.append(f"  {member.filename}{detail}")
            if status == "pending" and not _matches_snapshot(root, PENDING, member):
                problems.append(member.filename)
                lines.append(f"  Changed or missing: {PENDING}/{member.filename}")
                lines.append(
                    "  Run: "
                    + shlex.join(["kb", "curate", "drop", batch.id, member.filename])
                    + " --reason TEXT"
                )
        omitted = len(members) - MAX_REPORT_ITEMS
        if omitted > 0:
            lines.append(f"  ... {omitted} more {status} item(s)")

    for member in batch.members:
        if member.status == "archiving":
            lines.append("Archive recovery:")
            lines.append("  Run: " + shlex.join(_completion_words(batch.id, member)))
        elif member.status == "complete" and not _matches_snapshot(
            root, ARCHIVED, member, archive=True
        ):
            lines.append(f"Inconsistent complete archive: {ARCHIVED}/{member.filename}")
            problems.append(member.filename)

    if curation.is_settled(batch):
        lines.append(_publication_line(root, batch))
    return "\n".join(lines) + "\n", int(bool(problems))


def _next(context: Context, batch: curation.Batch, query_override: str | None) -> tuple[str, int]:
    """Render the first pending member with recall context, without changing state."""
    if batch.pages:
        return f"{_page_batch_scope(batch, context.root)}\nNo observations in this batch.\n", 0
    recoverable = [member for member in batch.members if member.status == "archiving"]
    if recoverable:
        commands = [
            "Run: " + shlex.join(_completion_words(batch.id, member)) for member in recoverable
        ]
        return "\n".join(
            ["Batch has an interrupted archive; finish it before presenting more work.", *commands]
        ) + "\n", 1

    pending = next((member for member in batch.members if member.status == "pending"), None)
    if pending is None:
        return "No pending members; batch is locally settled and unpublished.\n", 0

    content = _snapshot_bytes(context.root, PENDING, pending)
    if content is None:
        command = (
            shlex.join(["kb", "curate", "drop", batch.id, pending.filename]) + " --reason TEXT"
        )
        return (
            f"Pending input is missing or changed: {PENDING}/{pending.filename}\nRun: {command}\n",
            1,
        )
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise KbError(f"{WHO}: pending observation is not valid UTF-8: {error.reason}") from error
    document = model.parse(f"{PENDING}/{pending.filename}", corpus.strip_bom(text))
    query = query_override if query_override is not None else (document.title or "")
    query_words = [query] if query else []
    sections = recall_command.matching_sections(context, query_words, limit=3)
    question_rows = recall_command.matching_open_question_rows(
        context, query_words, has_curated_matches=bool(sections)
    )
    return _render_next(batch, pending, content, text, query, sections, question_rows), 0


def _complete(
    context: Context,
    git_directory: Path,
    batch: curation.Batch,
    filename: str,
    disposition: curation.Disposition,
    destination_words: Sequence[str],
    reason: str | None,
) -> str:
    """Record an outcome and finish or resume its durable archive intent."""
    root = context.root
    _scan_completion_text(git_directory, destination_words, reason)
    member = next((item for item in batch.members if item.filename == filename), None)
    if member is None:
        raise KbError(f"{WHO}: not a batch member")
    try:
        destinations = _requested_destinations(root, destination_words, disposition, reason)
    except KbError as error:
        if member.status != "archiving":
            raise
        command = shlex.join(_completion_words(batch.id, member))
        raise KbError(f"{error}; resume with: {command}") from error

    if member.status == "complete":
        if not _same_outcome(member, disposition, destinations, reason):
            raise KbError(f"{WHO}: member is complete with a different outcome")
        pending_bytes = _member_file_bytes(root, PENDING, member.filename)
        archive_bytes = _member_file_bytes(root, ARCHIVED, member.filename)
        if pending_bytes is not None:
            raise KbError(f"{WHO}: completed member still has a pending copy; inspect manually")
        if (
            archive_bytes is None
            or hashlib.sha256(archive_bytes).hexdigest() != member.archive_sha256
        ):
            raise KbError(f"{WHO}: completed archive is missing or changed; inspect manually")
        return _archived_line(member.filename)

    if member.status not in {"pending", "archiving"}:
        raise KbError(f"{WHO}: cannot complete member in {member.status} state")
    if member.status == "archiving":
        if not _same_outcome(member, disposition, destinations, reason):
            command = shlex.join(_completion_words(batch.id, member))
            raise KbError(
                f"{WHO}: requested outcome differs from the stored archive intent; "
                f"resume with: {command}"
            )
        if tuple(destinations) != member.destinations:
            command = shlex.join(_completion_words(batch.id, member))
            raise KbError(
                f"{WHO}: destination heading changed since the archive intent; inspect the "
                f"article, then resume with: {command}"
            )
        try:
            return _resume_archive(context, git_directory, batch, member)
        except Exception as error:
            command = shlex.join(_completion_words(batch.id, member))
            raise KbError(
                f"{WHO}: archive operation failed: {error}; inspect the files, "
                f"then resume with: {command}"
            ) from error

    original = _member_file_bytes(root, PENDING, member.filename)
    if original is None or not _matches_bytes(member, original):
        raise KbError(f"{WHO}: input is changed or missing")
    if _member_file_bytes(root, ARCHIVED, member.filename) is not None:
        raise KbError(f"{WHO}: archive already exists: {ARCHIVED}/{member.filename}")
    _refuse_inbound_pending_references(root, member.filename)

    try:
        original_text = original.decode("utf-8")
    except UnicodeDecodeError as error:
        raise KbError(f"{WHO}: pending observation is not valid UTF-8: {error.reason}") from error
    try:
        rendered = archive.render(
            original_text,
            disposition,
            member.original_sha256,
            batch.id,
            destinations,
            reason,
        ).encode("utf-8")
    except (model.FrontMatterEditError, curation.StateError) as error:
        raise KbError(f"{WHO}: unsafe pending front matter or outcome: {error}") from error

    intent = curation.begin_archive(
        member,
        disposition,
        destinations,
        reason,
        hashlib.sha256(rendered).hexdigest(),
    )
    intent_batch = curation.replace_member(batch, intent)
    manifest = batch_path(root, batch.id)
    try:
        _replace_manifest(git_directory, manifest, intent_batch)
        return _resume_archive(context, git_directory, intent_batch, intent)
    except Exception as error:
        persisted = _read_batch(root, batch.id)
        persisted_member = next(item for item in persisted.members if item.filename == filename)
        if persisted_member.status in {"archiving", "complete"}:
            command = shlex.join(_completion_words(batch.id, persisted_member))
            raise KbError(
                f"{WHO}: archive operation failed: {error}; inspect the files, "
                f"then resume with: {command}"
            ) from error
        raise


def _transition_member(
    context: Context,
    git_directory: Path,
    batch: curation.Batch,
    filename: str,
    reason: str,
    outcome: str,
) -> str:
    """Defer an unchanged input or drop a changed/missing one in the manifest only."""
    _scan_completion_text(git_directory, (), reason)
    if not reason.strip() or "\n" in reason or "\r" in reason:
        raise KbError(f"{WHO}: {outcome} reason must be nonempty and single-line")
    member = next((item for item in batch.members if item.filename == filename), None)
    if member is None:
        raise KbError(f"{WHO}: not a batch member")
    if member.status == outcome:
        if member.reason == reason:
            return f"{outcome.capitalize()}: {filename} in batch {batch.id}\n"
        raise KbError(f"{WHO}: member is already {outcome} with a different reason")
    if member.status != "pending":
        verb = "defer" if outcome == "deferred" else "drop"
        raise KbError(f"{WHO}: cannot {verb} member in {member.status} state")

    content = _member_file_bytes(context.root, PENDING, filename)
    unchanged = content is not None and _matches_bytes(member, content)
    if outcome == "deferred":
        if not unchanged:
            raise KbError(f"{WHO}: input is changed or missing; use drop to settle this member")
        updated = curation.defer_member(member, reason)
    else:
        if unchanged:
            raise KbError(f"{WHO}: input is unchanged; use defer to keep it for a later batch")
        updated = curation.drop_member(member, reason)

    updated_batch = curation.replace_member(batch, updated)
    _replace_manifest(
        git_directory,
        batch_path(context.root, batch.id),
        updated_batch,
    )
    return f"{outcome.capitalize()}: {filename} in batch {batch.id}\n"


def _resume_archive(
    context: Context,
    git_directory: Path,
    batch: curation.Batch,
    member: curation.Member,
) -> str:
    """Apply the recovery table to an already persisted archive intent."""
    root = context.root
    stored_destinations = _requested_destinations(
        root,
        [destination.locator for destination in member.destinations],
        cast(curation.Disposition, member.disposition),
        member.reason,
    )
    if stored_destinations != member.destinations:
        raise KbError(f"{WHO}: a destination heading changed; inspect the archive intent")
    _refuse_inbound_pending_references(root, member.filename)

    pending_bytes = _member_file_bytes(root, PENDING, member.filename)
    archive_bytes = _member_file_bytes(root, ARCHIVED, member.filename)
    pending_exists = _member_file_exists(root, PENDING, member.filename)
    archive_exists = _member_file_exists(root, ARCHIVED, member.filename)
    if pending_exists and (pending_bytes is None or not _matches_bytes(member, pending_bytes)):
        raise KbError(f"{WHO}: pending copy changed; manual inspection needed")
    if archive_exists and (
        archive_bytes is None or hashlib.sha256(archive_bytes).hexdigest() != member.archive_sha256
    ):
        raise KbError(f"{WHO}: archive conflicts with the stored intent; manual inspection needed")
    if not pending_exists and not archive_exists:
        raise KbError(f"{WHO}: both copies are missing; manual inspection needed")

    if pending_exists and not archive_exists:
        assert pending_bytes is not None
        try:
            original_text = pending_bytes.decode("utf-8")
            rendered = archive.render(
                original_text,
                cast(curation.Disposition, member.disposition),
                member.original_sha256,
                batch.id,
                member.destinations,
                member.reason,
            ).encode("utf-8")
        except (UnicodeDecodeError, model.FrontMatterEditError, curation.StateError) as error:
            raise KbError(f"{WHO}: cannot reconstruct the expected archive: {error}") from error
        if hashlib.sha256(rendered).hexdigest() != member.archive_sha256:
            raise KbError(f"{WHO}: reconstructed archive does not match the stored intent")
        source_mode = (root / PENDING / member.filename).stat().st_mode
        publish_archive(root, git_directory, member.filename, rendered, stat.S_IMODE(source_mode))
        archive_exists = True

    if pending_exists:
        _remove_pending(root, member)

    completed = curation.finish_archive(member)
    completed_batch = curation.replace_member(batch, completed)
    _replace_manifest(git_directory, batch_path(root, batch.id), completed_batch)
    return _archived_line(member.filename)


def _amend(
    root: Path,
    git_directory: Path,
    batch: curation.Batch,
    filename: str,
    destination_words: Sequence[str],
) -> str:
    """Replace a completed member's destinations."""
    _scan_completion_text(git_directory, destination_words, None)
    member = next((item for item in batch.members if item.filename == filename), None)
    if member is None:
        raise KbError(f"{WHO}: not a batch member")
    if member.status != "complete" or member.disposition not in {"incorporated", "duplicate"}:
        raise KbError(f"{WHO}: only a completed incorporated or duplicate member can be amended")
    if _committed_batch(root, batch) is not None:
        raise KbError(f"{WHO}: batch {batch.id} is already committed")
    destinations = _requested_destinations(
        root, destination_words, cast(curation.Disposition, member.disposition), None
    )
    amended = dataclasses.replace(member, destinations=destinations)
    _replace_manifest(
        git_directory, batch_path(root, batch.id), curation.replace_member(batch, amended)
    )
    listing = ", ".join(destination.locator for destination in destinations)
    return f"Amended: {filename} -> {listing}\n"


def _requested_destinations(
    root: Path,
    words: Sequence[str],
    disposition: curation.Disposition,
    reason: str | None,
) -> tuple[curation.Destination, ...]:
    """Resolve, canonicalize, and validate a caller's outcome destinations."""
    if disposition == "ephemeral":
        if words:
            raise KbError(f"{WHO}: ephemeral outcome does not accept destinations")
        if reason is None or not reason.strip() or "\n" in reason or "\r" in reason:
            raise KbError(f"{WHO}: ephemeral outcome needs a nonempty single-line --reason")
        return ()
    if reason is not None:
        raise KbError(f"{WHO}: --reason is only valid for an ephemeral outcome")
    if not words:
        raise KbError(f"{WHO}: {disposition} outcome needs at least one knowledge destination")

    destinations: list[curation.Destination] = []
    seen: set[str] = set()
    for word in words:
        locator = locators.parse_locator(word)
        relpath = corpus.resolve_path(root, locator.path, WHO)
        if relpath is None:
            raise KbError(f"{WHO}: no such destination: {word}")
        if not relpath.startswith("knowledge/") or not relpath.endswith(".md"):
            raise KbError(f"{WHO}: destination must resolve under knowledge/: {relpath}")
        path = root / relpath
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            raise KbError(f"{WHO}: destination must name a contained Markdown file: {relpath}")
        document = corpus.read_document(root, relpath)
        fragment = locator.fragment
        heading: str | None = None
        if fragment is not None:
            selection = locators.select(document, fragment)
            if selection is None:
                available = [f"  {item}" for item in locators.outline(document)]
                raise KbError(
                    "\n".join(
                        [f"{WHO}: {relpath} has no section {fragment}. Its locators:", *available]
                    )
                )
            heading = selection.heading
        if disposition == "duplicate" and (
            fragment is None or locators.NUMBERED.fullmatch(fragment) is None
        ):
            raise KbError(f"{WHO}: duplicate destinations must name numbered sections")
        canonical = relpath if fragment is None else f"{relpath}#{fragment}"
        if canonical in seen:
            continue
        seen.add(canonical)
        destinations.append(curation.Destination(canonical, heading))
    return tuple(destinations)


def _same_outcome(
    member: curation.Member,
    disposition: curation.Disposition,
    destinations: Sequence[curation.Destination],
    reason: str | None,
) -> bool:
    """Compare outcome fields and canonical locators, excluding current heading text."""
    stored = tuple(item.locator for item in member.destinations)
    requested = tuple(item.locator for item in destinations)
    return member.disposition == disposition and member.reason == reason and stored == requested


def _scan_completion_text(
    git_directory: Path, destination_words: Sequence[str], reason: str | None
) -> None:
    """Scan supplied locators and reasons before diagnostics or state writes."""
    entries = [(f"destination {index}", word) for index, word in enumerate(destination_words, 1)]
    if reason is not None:
        entries.append(("--reason", reason))
    if not entries:
        return
    scan_directory = scratch.shared_directory(git_directory, WHO)
    for label, value in entries:
        findings = secrets.findings(scan_directory, value)
        if findings:
            detectors = ", ".join(sorted({detector for detector, _line in findings}))
            raise KbError(f"{WHO}: possible secret in {label}: {detectors}")


def _refuse_inbound_pending_references(root: Path, filename: str) -> None:
    """Refuse curated documents that still point at the pending file."""
    found = inbound_references(root).get((root / PENDING / filename).resolve(), [])
    if found:
        lines = [
            f"{WHO}: references still target the pending observation {PENDING}/{filename}:",
            *(f"  {item}" for item in sorted(set(found))),
        ]
        raise KbError("\n".join(lines))


def inbound_references(root: Path) -> dict[Path, list[str]]:
    """Map each resolved target of a relative reference in curated documents to its sources."""
    found: dict[Path, list[str]] = {}
    for directory in ("knowledge", "sources"):
        for relpath in corpus.markdown_files(root, directory):
            document = corpus.read_document(root, relpath)
            for reference in lint.references(document):
                target_text = reference.destination.partition("#")[0]
                if (
                    not target_text
                    or target_text.startswith("/")
                    or target_text.startswith("//")
                    or PureWindowsPath(target_text).is_absolute()
                ):
                    continue
                try:
                    target = ((root / relpath).parent / target_text).resolve()
                except (OSError, RuntimeError) as error:
                    raise KbError(
                        f"{WHO}: cannot resolve a reference in {relpath}: {error}"
                    ) from error
                found.setdefault(target, []).append(
                    f"{reference.source_path}:{reference.line} (link)"
                )
    return found


def batch_path(root: Path, run_id: str) -> Path:
    """The validated file path for a batch manifest that must already exist."""
    directory = _fixed_directory(root, BATCHES, create=False)
    assert directory is not None
    path = directory / f"{run_id}.json"
    if path.is_symlink() or not path.is_file():
        raise KbError(f"{WHO}: batch manifest is missing or unsafe: {run_id}")
    return path


def _replace_manifest(git_directory: Path, target: Path, batch: curation.Batch) -> None:
    """Atomically replace one existing manifest from the common Git scratch directory."""
    temporary = _write_scratch_file(git_directory, curation.render_batch(batch).encode("utf-8"))
    try:
        if target.is_symlink() or not target.is_file():
            raise KbError(f"{WHO}: batch manifest is missing or unsafe: {target.name}")
        temporary.chmod(stat.S_IMODE(target.stat().st_mode))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def publish_archive(
    root: Path,
    git_directory: Path,
    filename: str,
    content: bytes,
    mode: int,
) -> None:
    """Atomically publish an archive without replacing an existing file."""
    directory = _fixed_directory(root, ARCHIVED, create=True)
    assert directory is not None
    target = directory / filename
    if target.exists() or target.is_symlink():
        raise KbError(f"{WHO}: archive already exists: {ARCHIVED}/{filename}")
    temporary = _write_scratch_file(git_directory, content)
    try:
        temporary.chmod(mode)
        try:
            os.link(temporary, target)
        except FileExistsError as error:
            raise KbError(f"{WHO}: archive already exists: {ARCHIVED}/{filename}") from error
    finally:
        temporary.unlink(missing_ok=True)


def _write_scratch_file(git_directory: Path, content: bytes) -> Path:
    """Write and fsync temporary bytes under the common Git scratch directory."""
    directory = scratch.shared_directory(git_directory, WHO)
    return scratch.create_file(directory, "curate-", ".tmp", content, flush=True)


def _remove_pending(root: Path, member: curation.Member) -> None:
    """Remove only a pending file that still matches its original snapshot."""
    if not _member_file_exists(root, PENDING, member.filename):
        raise KbError(f"{WHO}: pending copy disappeared before removal")
    content = _member_file_bytes(root, PENDING, member.filename)
    if content is None or not _matches_bytes(member, content):
        raise KbError(f"{WHO}: pending copy changed before removal")
    (root / PENDING / member.filename).unlink()


def _member_file_exists(root: Path, directory: str, filename: str) -> bool:
    """Whether a direct member file exists, rejecting symlinks and special files."""
    fixed_directory = _fixed_directory(root, directory, create=False, optional=True)
    if fixed_directory is None:
        return False
    path = fixed_directory / filename
    if path.is_symlink():
        raise KbError(f"{WHO}: unsafe symlink: {directory}/{filename}")
    if not path.exists():
        return False
    if not path.is_file():
        raise KbError(f"{WHO}: unsafe non-file: {directory}/{filename}")
    return True


def _member_file_bytes(root: Path, directory: str, filename: str) -> bytes | None:
    """Read one direct member file without following links or special files."""
    fixed_directory = _fixed_directory(root, directory, create=False, optional=True)
    if fixed_directory is None:
        return None
    path = fixed_directory / filename
    if path.is_symlink():
        raise KbError(f"{WHO}: unsafe symlink: {directory}/{filename}")
    if not path.exists():
        return None
    if not path.is_file():
        raise KbError(f"{WHO}: unsafe non-file: {directory}/{filename}")
    return path.read_bytes()


def _matches_bytes(member: curation.Member, content: bytes) -> bool:
    """Whether bytes match both fields of the pending snapshot."""
    return len(content) == member.original_bytes and hashlib.sha256(content).hexdigest() == (
        member.original_sha256
    )


def _archived_line(filename: str) -> str:
    """The success line shared by initial completion and recovery."""
    return f"Archived: {PENDING}/{filename} -> {ARCHIVED}/{filename}\n"


def _render_next(
    batch: curation.Batch,
    member: curation.Member,
    content: bytes,
    text: str,
    query: str,
    sections: Sequence[str],
    question_rows: Sequence[str],
) -> str:
    """Format the observation's curation view and bounded context in the documented order."""
    shown = curation_view.render(text, f"{PENDING}/{member.filename}")
    complete_count = sum(item.status == "complete" for item in batch.members)
    deferred_count = sum(item.status == "deferred" for item in batch.members)
    dropped_count = sum(item.status == "dropped" for item in batch.members)
    pending_count = sum(item.status == "pending" for item in batch.members)
    lines = [
        f"Batch: {batch.id}",
        f"Progress: {complete_count} complete, {deferred_count} deferred, "
        f"{dropped_count} dropped of {len(batch.members)}; {pending_count} pending",
        f"Pending locator: {PENDING}/{member.filename}",
        f"Input bytes: {len(content)}",
        f"Shown bytes: {len(shown.encode('utf-8'))}",
        f"SHA-256: {member.original_sha256}",
        "Observation:",
    ]
    output = "\n".join(lines) + "\n" + shown
    if not shown.endswith("\n"):
        output += "\n"
    output += f"\nQuery: {query}\n"
    if sections:
        output += "Matching curated sections:\n" + "".join(sections)
    elif query:
        output += f'No curated sections match "{query}".\n'
    else:
        output += "No curated sections match an empty query.\n"
    if question_rows:
        output += "Related open questions:\n"
        output += "\n".join(question_rows) + "\n"
        output += evidence.READ_WITH + "\n"
    else:
        output += "No related open questions.\n"

    complete = shlex.join(
        ["kb", "curate", "complete", batch.id, member.filename, "--disposition", "incorporated"]
    )
    duplicate = shlex.join(
        ["kb", "curate", "complete", batch.id, member.filename, "--disposition", "duplicate"]
    )
    ephemeral = shlex.join(
        ["kb", "curate", "complete", batch.id, member.filename, "--disposition", "ephemeral"]
    )
    defer = shlex.join(["kb", "curate", "defer", batch.id, member.filename])
    output += (
        "Commands:\n"
        f"  {complete} LOCATOR...\n"
        f"  {duplicate} LOCATOR...\n"
        f"  {ephemeral} --reason TEXT\n"
        f"  {defer} --reason TEXT\n"
        "Close supported gaps with kb resolve; leave unanswered questions open.\n"
    )
    return output


def _completion_words(run_id: str, member: curation.Member) -> list[str]:
    """Reconstruct the exact complete invocation represented by an archive intent."""
    if member.disposition is None:
        raise curation.StateError("archiving member has no disposition")
    words = [
        "kb",
        "curate",
        "complete",
        run_id,
        member.filename,
        "--disposition",
        member.disposition,
    ]
    if member.disposition == "ephemeral":
        words.extend(["--reason", member.reason or ""])
    else:
        words.extend(destination.locator for destination in member.destinations)
    return words


def _start_report(
    run_id: str | None,
    max_bytes: int,
    eligible_count: int,
    selection: curation.Selection,
    entries: Sequence[QueueEntry],
    open_question_count: int,
    *,
    show_budget: bool = True,
) -> str:
    """Render the bounded queue and selection report."""
    lines = []
    if run_id is not None:
        lines.append(f"Created batch: {run_id}")
    lines.extend(
        [
            f"Selected: {len(selection.selected)} observation(s)",
            f"Selected bytes: {selection.selected_bytes}",
            f"Eligible pending observations: {eligible_count}",
        ]
    )
    if show_budget:
        lines.append(f"Input budget: {max_bytes} bytes")
    lines.append(f"Open questions: {open_question_count}")
    if selection.skipped:
        skipped_bytes = sum(item.size for item in selection.skipped)
        lines.append(f"Skipped: {len(selection.skipped)} observation(s), {skipped_bytes} bytes")
        for item in selection.skipped[:MAX_REPORT_ITEMS]:
            lines.append(f"  {item.filename} ({item.size} bytes)")
        _omitted_line(lines, len(selection.skipped), "skipped")
    if selection.larger_than_budget:
        largest = max(item.size for item in selection.larger_than_budget)
        lines.append(
            f"Larger than budget: {len(selection.larger_than_budget)} observation(s); "
            f"largest is {largest} bytes"
        )
        for item in selection.larger_than_budget[:MAX_REPORT_ITEMS]:
            filename = shlex.quote(item.filename)
            lines.append(
                "  Larger than --max-bytes; select alone: "
                f"kb curate start --max-bytes {item.size} {filename}"
            )
        _omitted_line(lines, len(selection.larger_than_budget), "larger-than-budget")

    warnings = [
        f"Metadata warning: {entry.snapshot.filename}: {warning}"
        for entry in entries
        for warning in entry.warnings
    ]
    lines.extend(warnings)
    return "\n".join(lines) + "\n"


def _omitted_line(lines: list[str], count: int, label: str) -> None:
    """Append a deterministic omitted count after a bounded list."""
    omitted = count - MAX_REPORT_ITEMS
    if omitted > 0:
        noun = "observation" if omitted == 1 else "observations"
        lines.append(f"  ... {omitted} more {label} {noun}")


def pending_entries(root: Path) -> list[QueueEntry]:
    """Read ordinary, non-hidden Markdown files directly under pending.

    The budget size of each entry is its original size; start replaces it with the shown size.
    """
    directory = _fixed_directory(root, PENDING, create=False, optional=True)
    if directory is None:
        return []
    entries: list[QueueEntry] = []
    for path in sorted(directory.iterdir(), key=lambda candidate: candidate.name):
        if path.name.startswith(".") or not path.name.endswith(".md"):
            continue
        if path.is_symlink():
            raise KbError(f"{WHO}: pending observation is a symlink: {path.name}")
        if not stat.S_ISREG(path.lstat().st_mode):
            continue
        if not path.resolve().is_relative_to(root.resolve()):
            raise KbError(f"{WHO}: pending observation escapes the content repository: {path.name}")
        curation.validate_filename(path.name)
        content = path.read_bytes()
        text = content.decode("utf-8")
        document = model.parse(path.name, corpus.strip_bom(text))
        created = evidence.created_date(document)
        warnings = []
        if created is None:
            raw_created = document.scalar("created")
            detail = "missing" if raw_created is None else "invalid"
            warnings.append(f"created date is {detail}; observation sorts after dated items")
        if document.title is None:
            warnings.append("title is missing")
        entries.append(
            QueueEntry(
                curation.PendingInput(path.name, content, created),
                tuple(warnings),
                document,
            )
        )
    return entries


def _with_shown_bytes(entries: Sequence[QueueEntry]) -> list[QueueEntry]:
    """The entries with the byte size of what next shows as each budget size."""
    shown: list[QueueEntry] = []
    for entry in entries:
        name = entry.snapshot.filename
        view = curation_view.render(entry.snapshot.content.decode("utf-8"), f"{PENDING}/{name}")
        snapshot = dataclasses.replace(entry.snapshot, shown_bytes=len(view.encode("utf-8")))
        shown.append(dataclasses.replace(entry, snapshot=snapshot))
    return shown


def require_clean_tree(root: Path) -> None:
    """Refuse selection when the index or worktree contains non-lock changes."""
    result = git.run_bytes(
        root, "status", "--porcelain=v1", "-z", "--untracked-files=all", optional_locks=False
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise KbError(f"{WHO}: cannot inspect Git status" + (f": {detail}" if detail else ""))
    prefix = git_paths.repository_prefix(root, WHO)
    dirty = [
        git_paths.to_content_path(path, prefix)
        for entry in git_status.parse_porcelain(os.fsdecode(result.stdout), command=WHO)
        for path in (entry.path, entry.old_path)
        if path is not None
    ]
    if dirty:
        listing = ", ".join(sorted(set(dirty)))
        raise KbError(f"{WHO}: content repository has uncommitted changes: {listing}")


def has_open_batch(root: Path) -> str | None:
    """Return the run ID of an untracked or added batch manifest, if any."""
    status = git.run_bytes(
        root,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--no-renames",
        "--",
        BATCHES,
        optional_locks=False,
    )
    if status.returncode != 0:
        detail = status.stderr.decode("utf-8", errors="replace").strip()
        raise KbError(f"{WHO}: cannot inspect batch manifests" + (f": {detail}" if detail else ""))
    prefix = git_paths.repository_prefix(root, WHO)
    for entry in git_status.parse_porcelain(os.fsdecode(status.stdout), command=WHO):
        if entry.code != "??" and not entry.code.startswith("A"):
            continue
        path = Path(git_paths.to_content_path(entry.path, prefix))
        if path.parent.as_posix() != BATCHES or path.suffix != ".json":
            continue
        try:
            curation.validate_run_id(path.stem)
        except curation.StateError:
            continue
        return path.stem
    return None


def require_open_batch(root: Path, who: str) -> curation.Batch:
    """Return the open batch or tell the writer how to start one."""
    batch = read_open_batch(root)
    if batch is None:
        raise KbError(f"{who}: start a batch with kb curate start --pages PATH...")
    return batch


def require_page_batch(root: Path, who: str) -> curation.Batch:
    """Require a named page batch for a change to page paths."""
    batch = require_open_batch(root, who)
    if not batch.pages:
        raise KbError(
            f"{who}: finish the observation batch and start kb curate start --pages PATH..."
        )
    return batch


def read_open_batch(root: Path) -> curation.Batch | None:
    """Read the open batch, if present."""
    run_id = has_open_batch(root)
    return None if run_id is None else _read_batch(root, run_id)


def check_section_edit_scope(root: Path, path: str, who: str) -> None:
    """Check scope when an open batch exists. Section edits also work outside batches."""
    batch = read_open_batch(root)
    if batch is not None:
        check_page_scope(root, batch, path, who)


def check_page_scope(root: Path, batch: curation.Batch, path: str, who: str) -> None:
    """Allow declared pages and new pages in a page batch."""
    if batch.pages and path not in batch.pages:
        tracked = git.run_bytes(
            root, "--literal-pathspecs", "ls-files", "-z", "--", path, optional_locks=False
        )
        if tracked.returncode != 0:
            raise KbError(f"{who}: cannot check page batch scope: {path}")
        if tracked.stdout:
            raise KbError(f"{who}: page is outside the batch scope: {path}")


def check_existing_batches(root: Path) -> None:
    """Refuse active new batches without changing them."""
    directory = _fixed_directory(root, BATCHES, create=False, optional=True)
    if directory is None:
        return
    for path in sorted(directory.iterdir(), key=lambda candidate: candidate.name):
        if path.suffix == ".json":
            if path.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
                raise KbError(f"{WHO}: malformed batch manifest: {path.name}")
            batch = _load_batch_file(path)
            if batch.id != path.stem:
                raise KbError(f"{WHO}: batch identifier does not match filename: {path.name}")
            active = [
                member.filename
                for member in batch.members
                if member.status in {"pending", "archiving"}
            ]
            if active:
                raise KbError(f"{WHO}: another batch has pending or archiving work: {path.name}")


def doctor_findings(root: Path) -> tuple[str, ...]:
    """Read-only findings for doctor: batch state, retained refs, and malformed manifests.

    Batch findings name the command that settles or publishes them. Nothing is written.
    """
    directory = _fixed_directory(root, BATCHES, create=False, optional=True)
    findings: list[str] = []
    paths = (
        []
        if directory is None
        else sorted(directory.iterdir(), key=lambda candidate: candidate.name)
    )
    manifests = {path.stem for path in paths if path.suffix == ".json"}
    ref_names: tuple[str, ...] = ()
    if git.run(root, "rev-parse", "--git-dir", optional_locks=False).returncode == 0:
        ref_names = curation_refs.refs(root)
        manifests = _worktree_manifest_ids(root)
        for name in ref_names:
            run_id = _ref_batch_id(name)
            if run_id in manifests:
                continue
            finding = f"orphaned curation ref {name}; batch manifest is missing"
            if run_id is not None:
                finding += f"; clear with: kb curate abandon {run_id}"
            findings.append(finding)
    for path in paths:
        if path.suffix == ".json":
            try:
                batch = _load_batch_file(path)
            except KbError as error:
                findings.append(str(error))
                continue
            if batch.id != path.stem:
                findings.append(f"batch identifier does not match filename: {path.name}")
            elif any(member.status in {"pending", "archiving"} for member in batch.members):
                findings.append(
                    f"batch {batch.id} has unsettled work; run: kb curate status {batch.id}"
                )
            else:
                commit = _committed_batch(root, batch)
                batch_refs = [name for name in ref_names if _ref_batch_id(name) == batch.id]
                if commit is not None and batch_refs:
                    findings.append(
                        f"batch {batch.id} has curation refs {', '.join(batch_refs)}; run: "
                        f"kb curate finish {batch.id}"
                    )
                findings.extend(_settled_finding(root, batch))
    return tuple(findings)


def _clear_stranded_refs(root: Path, run_id: str) -> int:
    """Clear refs only when no commit, stash, or worktree still holds the batch manifest.

    This is the state `git rebase --skip` of a batch commit leaves behind.
    """
    if not any(_ref_batch_id(name) == run_id for name in curation_refs.refs(root)):
        raise KbError(f"{WHO}: batch not found: {run_id}")
    if _rebase_in_progress(root):
        raise KbError(
            f"{WHO}: a rebase is in progress; run git rebase --continue or git rebase --abort, "
            f"then rerun: kb curate abandon {run_id}"
        )
    if run_id in _worktree_manifest_ids(root):
        raise KbError(f"{WHO}: batch {run_id} is open in another worktree")
    stashes = git.run(root, "stash", "list", "--format=%H", optional_locks=False)
    if stashes.returncode != 0:
        raise KbError(f"{WHO}: cannot list stashes")
    stash_commits = stashes.stdout.split()
    stash_parents: list[str] = []
    for stash in stash_commits:
        for parent_number in (2, 3):
            parent = git.run(
                root,
                "rev-parse",
                "--verify",
                "--quiet",
                f"{stash}^{parent_number}",
                optional_locks=False,
            )
            if parent.returncode == 0:
                stash_parents.append(parent.stdout.strip())
    holders = git.run(
        root,
        "log",
        "--all",
        *stash_commits,
        *stash_parents,
        "--format=%H",
        "--diff-filter=A",
        "--",
        f"{BATCHES}/{run_id}.json",
        optional_locks=False,
    )
    if holders.returncode != 0:
        raise KbError(f"{WHO}: cannot search history for batch {run_id}")
    if holders.stdout.strip():
        holder = holders.stdout.split()[0]
        raise KbError(
            f"{WHO}: commit {holder} still holds batch {run_id}; check out its branch or "
            f"apply its stash, then run kb curate finish {run_id}"
        )
    curation_refs.delete(root, run_id)
    sys.stdout.write(f"Cleared refs for batch {run_id}; no commit, stash, or worktree holds it.\n")
    return 0


def _worktree_manifest_ids(root: Path) -> set[str]:
    """Find batch manifests in every linked worktree before calling a ref orphaned."""
    result = git.run(root, "worktree", "list", "--porcelain", optional_locks=False)
    if result.returncode != 0:
        detail = result.stderr.rstrip("\n")
        raise KbError("curate: cannot list worktrees" + (f": {detail}" if detail else ""))
    worktrees = [
        Path(line.removeprefix("worktree "))
        for line in result.stdout.splitlines()
        if line.startswith("worktree ")
    ]
    prefix = git_paths.repository_prefix(root, WHO)
    manifests: set[str] = set()
    for worktree in worktrees:
        directory = _fixed_directory(worktree / prefix, BATCHES, create=False, optional=True)
        if directory is None:
            continue
        manifests.update(
            path.stem
            for path in directory.iterdir()
            if path.suffix == ".json" and not path.is_symlink() and path.is_file()
        )
    return manifests


def _ref_batch_id(name: str) -> str | None:
    """Extract a run ID from a curation ref name, or return None for malformed refs."""
    parts = name.split("/")
    if len(parts) != 5 or parts[:3] != ["refs", "kb", "curate"]:
        return None
    try:
        curation.validate_run_id(parts[3])
    except curation.StateError:
        return None
    if parts[4] not in curation_refs.KINDS:
        return None
    return parts[3]


def _settled_finding(root: Path, batch: curation.Batch) -> list[str]:
    """The finding for a settled batch that is not yet published, or none."""
    commit = _committed_batch(root, batch)
    branch = _branch(root)
    if commit is not None and branch is not None and _is_published(root, commit, branch):
        return []
    if commit is None:
        return [f"batch {batch.id} is settled but not committed; run: kb curate status {batch.id}"]
    return [f"batch {batch.id} is committed but not published; run: kb curate finish {batch.id}"]


def _read_batch(root: Path, run_id: str) -> curation.Batch:
    """Read one safely contained manifest after validating its bare run identifier."""
    curation.validate_run_id(run_id)
    directory = _fixed_directory(root, BATCHES, create=False, optional=True)
    if directory is None:
        raise KbError(f"{WHO}: batch not found: {run_id}")
    path = directory / f"{run_id}.json"
    if path.is_symlink() or not path.is_file():
        raise KbError(f"{WHO}: batch not found: {run_id}")
    batch = _load_batch_file(path)
    if batch.id != run_id:
        raise KbError(f"{WHO}: batch identifier does not match filename: {path.name}")
    return batch


def _load_batch_file(path: Path) -> curation.Batch:
    """Load a manifest and attach its filename to validation errors."""
    try:
        return curation.load_batch(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, curation.StateError) as error:
        raise KbError(f"{WHO}: malformed batch manifest {path.name}: {error}") from error


def _matches_snapshot(
    root: Path,
    directory: str,
    member: curation.Member,
    *,
    archive: bool = False,
) -> bool:
    """Whether a safe file currently matches a pending or archived state hash."""
    return _snapshot_bytes(root, directory, member, archive=archive) is not None


def _snapshot_bytes(
    root: Path,
    directory: str,
    member: curation.Member,
    *,
    archive: bool = False,
) -> bytes | None:
    """Read a safe file only when it matches the hash and size recorded in state."""
    fixed_directory = _fixed_directory(root, directory, create=False, optional=True)
    if fixed_directory is None:
        return None
    path = fixed_directory / member.filename
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    expected_hash = member.archive_sha256 if archive else member.original_sha256
    expected_bytes = None if archive else member.original_bytes
    if hashlib.sha256(data).hexdigest() != expected_hash:
        return None
    if expected_bytes is not None and len(data) != expected_bytes:
        return None
    return data


def _fixed_directory(
    root: Path,
    relative: str,
    *,
    create: bool,
    optional: bool = False,
) -> Path | None:
    """Resolve a fixed content directory without following symlink components."""
    return fixed_directory(root, relative, command=WHO, create=create, optional=optional)


def _publish_manifest(git_directory: Path, target: Path, text: str) -> None:
    """Publish one manifest atomically from the common Git directory's scratch area."""
    directory = scratch.shared_directory(git_directory, WHO)
    temporary = scratch.create_file(
        directory, "curate-", ".json", text.encode("utf-8"), mode=0o666, flush=True
    )
    try:
        if target.exists() or target.is_symlink():
            raise KbError(f"{WHO}: batch manifest already exists: {target.name}")
        try:
            os.link(temporary, target)
        except FileExistsError as error:
            raise KbError(f"{WHO}: batch manifest already exists: {target.name}") from error
    finally:
        temporary.unlink(missing_ok=True)
