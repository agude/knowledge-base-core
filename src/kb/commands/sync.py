"""kb sync: harvest finished transcripts, commit them, and sync the content repository."""

import os
import shutil
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from kb import (
    __version__,
    args,
    commit,
    config,
    dates,
    git,
    git_paths,
    harvest,
    lock,
    machine,
    meta,
    model,
    observation,
    remote,
    scratch,
    secrets,
    sync_state,
    token_cache,
    transcript_cache,
    triage,
)
from kb.args import Spec
from kb.config import content_root
from kb.content_paths import fixed_directory
from kb.errors import KbError
from kb.hosts import antigravity, claude, codex, goose
from kb.platform import config_file, goose_sessions
from kb.remote import RemoteStatus as RemoteStatus
from kb.transcript_observation import (
    ContentLine,
    redact_messages,
    scan_text,
    title_after_scan,
    title_candidates,
)
from kb.transcript_observation import (
    render as render_observation,
)
from kb.transcript_observation import (
    validate as validate_observation,
)
from kb.transcripts import App, Session, add_invoked

PENDING = "observations/pending"
ARCHIVED = "observations/archived"
TMP = sync_state.TMP
MAX_NAME_TRIES = 5
REDACTION_PASSES = 3
DISAGREEING_PATHS = "the paths do not agree on the commit outcome"
SPEC = Spec(
    usage="sync [--status] [--no-push] [--dry-run]",
    summary=(
        "Harvest finished Claude Code, Codex, Goose, and Antigravity transcripts, commit the "
        "observations, and sync the content repository with origin."
    ),
    switches=frozenset({"--status", "--no-push", "--dry-run"}),
)


@dataclass(frozen=True)
class Failure:
    """A session-level problem that makes the completed run exit nonzero."""

    session: str
    reason: str


@dataclass(frozen=True)
class ScanResult:
    """Parsed transcript candidates and files that could not be read or identified."""

    candidates: tuple[harvest.Candidate, ...]
    failures: tuple[Failure, ...]


@dataclass(frozen=True)
class Prepared:
    """A validated observation ready to write, or the reason it must be skipped."""

    text: str | None
    reason: str | None
    messages: int
    redacted_by_detector: Mapping[str, int]
    rule: triage.Rule | None = None

    @property
    def redacted_lines(self) -> int:
        """The count of distinct content lines removed from the rendered observation."""
        return sum(self.redacted_by_detector.values())

    @property
    def byte_count(self) -> int:
        """The UTF-8 size of the observation, or zero when it was skipped."""
        return 0 if self.text is None else len(self.text.encode("utf-8"))


def run(words: Sequence[str]) -> int:
    """Run sync, status, or dry-run and return its exit status."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if parsed.words:
        raise SPEC.usage_error()
    status = "--status" in parsed.switches
    no_push = "--no-push" in parsed.switches
    dry_run = "--dry-run" in parsed.switches
    if sum((status, dry_run, no_push)) > 1 and (status or dry_run):
        raise SPEC.usage_error()

    environ = os.environ
    configuration = config_file(environ, sys.platform, Path.home())
    try:
        root = content_root(environ, configuration)
        harvest_since = config.read_harvest_since(configuration)
        former_hosts = config.read_former_hosts(configuration)
        now = dates.now(environ)
        host = machine.current_host()
        git_directory = lock.git_dir(root, "sync")
    except KbError as error:
        raise KbError(f"sync: {error}") from None
    except (OSError, UnicodeError) as error:
        raise KbError(f"sync: {error}") from None

    if dry_run:
        return _dry_run(
            root, git_directory, environ, host, now, harvest_since, former_hosts=former_hosts
        )
    try:
        wait = lock.parse_wait(environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise SPEC.usage_error() from None
    backend = lock.default_backend(sys.platform)
    try:
        with lock.write_lock(git_directory, wait, backend):
            if status:
                return _status(root, environ, host, now, harvest_since, former_hosts=former_hosts)
            return _sync(
                root,
                git_directory,
                environ,
                host,
                now,
                harvest_since,
                no_push,
                former_hosts=former_hosts,
            )
    except lock.LockBusy as busy:
        raise KbError(
            f"sync: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except KbError as error:
        message = str(error)
        if message.startswith("sync:"):
            raise
        raise KbError(f"sync: {message}") from None
    except (OSError, UnicodeError) as error:
        raise KbError(f"sync: {error}") from None


def recover_and_harvest(
    root: Path,
    git_directory: Path,
    environ: Mapping[str, str],
    host: str,
    now: datetime,
    harvest_since: datetime | None,
    *,
    former_hosts: frozenset[str] = frozenset(),
) -> tuple[tuple[str, ...], tuple[str, ...], str | None]:
    """Recover this host's interrupted observations, then harvest finished transcripts.

    Prints the harvest totals and returns the warnings and the errors for the caller to
    report, and, separately, the warning about a commit that Git reported as failed although
    it exists, which is also among the warnings. The caller holds the writer lock; this
    function takes none.
    """
    errors: list[str] = []
    warnings: list[str] = []
    commit_warning: str | None = None
    try:
        recover(root, git_directory, host, former_hosts=former_hosts)
    except (OSError, UnicodeError, KbError) as error:
        errors.append(f"sync: recovery failed: {error}")

    if harvest_since is not None:
        with _scanner_workspace(git_directory, standalone=False) as scan_directory:
            candidates = scan_transcripts(environ, root, store=True)
            errors.extend(_failure_text(failure) for failure in candidates.failures)
            records = _head_records(root)
            state = _harvest_state(records, candidates.candidates, host, former_hosts)
            selection = harvest.select_candidates(candidates.candidates, state, now, harvest_since)
            selection, unreadable = _hydrated(selection, candidates.candidates)
            errors.extend(_failure_text(failure) for failure in unreadable)
            warnings.extend(selection.warnings)
            _write_record_counts(candidates.candidates)
            harvested, messages, byte_count, redacted, detectors = _write_selection(
                root, selection.plans, scan_directory, host, now
            )
            errors.extend(harvested.failures)
            commit_warning = harvested.warning
            if commit_warning is not None:
                warnings.append(commit_warning)
        archived = f" ({harvested.triaged} archived by triage)" if harvested.triaged else ""
        sys.stdout.write(f"Harvested: {harvested.count} session transcript(s){archived}\n")
        if messages or byte_count or redacted:
            sys.stdout.write(
                f"Harvest totals: {messages} messages, {byte_count} bytes, "
                f"{redacted} redacted lines\n"
            )
        if detectors:
            sys.stdout.write(f"Redacted by detector: {_format_counts(detectors)}\n")
    return tuple(warnings), tuple(errors), commit_warning


def _sync(
    root: Path,
    git_directory: Path,
    environ: Mapping[str, str],
    host: str,
    now: datetime,
    harvest_since: datetime | None,
    no_push: bool,
    *,
    former_hosts: frozenset[str] = frozenset(),
) -> int:
    """Run recovery, optional harvest, then pull and push when the tree is clean.

    Records the outcome in the sync state file. Returns 1 when any step failed, else 0.
    """
    try:
        dirty, failures, commit_warning = _integrate(
            root,
            git_directory,
            environ,
            host,
            now,
            harvest_since,
            no_push,
            former_hosts=former_hosts,
        )
    except (KbError, OSError, UnicodeError) as error:
        _record_outcome(git_directory, now, "error", _labelled(str(error)))
        raise
    if failures:
        _record_outcome(git_directory, now, "error", failures[0])
        return 1
    _record_outcome(git_directory, now, "dirty" if dirty else "ok", commit_warning)
    return 0


def _integrate(
    root: Path,
    git_directory: Path,
    environ: Mapping[str, str],
    host: str,
    now: datetime,
    harvest_since: datetime | None,
    no_push: bool,
    *,
    former_hosts: frozenset[str] = frozenset(),
) -> tuple[bool, list[str], str | None]:
    """Harvest, then integrate with origin when the worktree is clean.

    Prints what sync prints. Returns whether the worktree was dirty, every failure line, and
    the warning about a commit that Git reported as failed although it exists.
    """
    warnings, errors, commit_warning = recover_and_harvest(
        root, git_directory, environ, host, now, harvest_since, former_hosts=former_hosts
    )
    for warning in warnings:
        sys.stderr.write(f"sync: warning: {warning}\n")
    for message in errors:
        sys.stderr.write(f"{message}\n")

    dirty = remote.dirty_paths(root)
    if dirty:
        sys.stderr.write(f"sync: uncommitted changes in {root}; not pulling or pushing\n")
        for path in dirty[:10]:
            sys.stderr.write(f"  {path}\n")
        return True, list(errors), commit_warning

    status, fetch_error = remote.fetch_status(root)
    if fetch_error is not None:
        sys.stderr.write(f"{fetch_error}\n")
        return False, [*errors, fetch_error], commit_warning
    assert status is not None
    actions, sync_errors = _sync_remote(root, status, no_push)
    for action in actions:
        sys.stdout.write(f"{action}\n")
    for message in sync_errors:
        sys.stderr.write(f"{message}\n")
    _refresh_cache(root)
    return False, [*errors, *sync_errors], commit_warning


def _refresh_cache(root: Path) -> None:
    """Bring the token cache up to date after the exchange. A failure is a warning only."""
    try:
        report = token_cache.refresh(root)
    except (KbError, OSError, UnicodeError) as error:
        sys.stderr.write(f"sync: warning: cannot refresh the token cache: {error}\n")
        return
    sys.stdout.write(
        f"Cache: {report.refreshed} refreshed, {report.restated} restated, "
        f"{report.removed} removed\n"
    )


def _record_outcome(git_directory: Path, now: datetime, outcome: str, message: str | None) -> None:
    """Replace the sync outcome record. A failed write is reported and changes no exit status.

    An ok run sets last_exchange to now. Other outcomes keep the previous exchange time. The
    caller holds the writer lock.
    """
    try:
        previous = sync_state.read(git_directory)
    except KbError:
        previous = None
    previous_exchange = None if previous is None else previous.last_exchange
    last_exchange = now if outcome == "ok" else previous_exchange
    state = sync_state.SyncState(
        kb_version=__version__,
        last_run=now,
        last_outcome=outcome,
        last_exchange=last_exchange,
        message=None if message is None else _first_line(message),
    )
    try:
        sync_state.write(git_directory, state)
    except (KbError, OSError, UnicodeError) as error:
        sys.stderr.write(f"sync: cannot record sync outcome: {error}\n")


def _labelled(text: str) -> str:
    """The text with the sync label that run() puts on its errors."""
    return text if text.startswith("sync:") else f"sync: {text}"


def _first_line(text: str) -> str:
    """The first line of a failure, which is the message that the outcome record keeps."""
    lines = text.splitlines()
    return lines[0] if lines else "sync failed"


@dataclass(frozen=True)
class Backlog:
    """The transcript scan and the harvest selection made from it."""

    scan: ScanResult
    selection: harvest.Selection


def backlog(
    root: Path,
    environ: Mapping[str, str],
    host: str,
    now: datetime,
    harvest_since: datetime | None,
    *,
    former_hosts: frozenset[str] = frozenset(),
) -> Backlog:
    """Scan transcripts and select what a harvest would take, reading HEAD only.

    Never fetches, locks, or writes. A caller that needs origin's state fetches it separately.
    """
    scanned = scan_transcripts(environ, root)
    state = _harvest_state(_head_records(root), scanned.candidates, host, former_hosts)
    selection = harvest.select_candidates(scanned.candidates, state, now, harvest_since)
    return Backlog(scanned, selection)


def _status(
    root: Path,
    environ: Mapping[str, str],
    host: str,
    now: datetime,
    harvest_since: datetime | None,
    *,
    former_hosts: frozenset[str] = frozenset(),
) -> int:
    """Fetch remote state and report transcript backlog plus ahead and behind counts."""
    errors: list[str] = []
    ready = waiting = 0
    if harvest_since is not None:
        found = backlog(root, environ, host, now, harvest_since, former_hosts=former_hosts)
        errors.extend(_failure_text(failure) for failure in found.scan.failures)
        ready, waiting = found.selection.ready_count, found.selection.waiting_count
    fetched, fetch_error = remote.fetch_status(root)
    if fetch_error is not None:
        errors.append(fetch_error)
    else:
        assert fetched is not None
        sys.stdout.write(f"Ready: {ready} session(s)\n")
        sys.stdout.write(f"Waiting: {waiting} session(s)\n")
        sys.stdout.write(f"Ahead: {fetched.ahead} commit(s)\n")
        sys.stdout.write(f"Behind: {fetched.behind} commit(s)\n")
    for error in errors:
        sys.stderr.write(f"{error}\n")
    return 1 if errors else 0


def _dry_run(
    root: Path,
    git_directory: Path,
    environ: Mapping[str, str],
    host: str,
    now: datetime,
    harvest_since: datetime | None,
    *,
    former_hosts: frozenset[str] = frozenset(),
) -> int:
    """Show the observations that would be written without locking or changing git state."""
    if harvest_since is None:
        sys.stdout.write("Totals: 0 sessions, 0 messages, 0 bytes, 0 redacted lines\n")
        return 0
    try:
        with _scanner_workspace(git_directory, standalone=True) as scan_directory:
            scanned = scan_transcripts(environ, root)
            records = _head_records(root)
            state = _harvest_state(records, scanned.candidates, host, former_hosts)
            selection = harvest.select_candidates(scanned.candidates, state, now, harvest_since)
            selection, unreadable = _hydrated(selection, scanned.candidates)
            failures = [*scanned.failures, *unreadable]
            prepared: list[tuple[harvest.HarvestPlan, Prepared]] = []
            for plan in selection.plans:
                result = _prepare(plan, scan_directory, host, now)
                if result.reason is not None:
                    failures.append(Failure(plan.session.id or "unknown", result.reason))
                else:
                    prepared.append((plan, result))
            totals = _totals(prepared)
            for plan, result in prepared:
                sys.stdout.write(
                    f"{plan.session.app} {plan.session.id} part {plan.part}: "
                    f"{result.messages} messages, {result.byte_count} bytes, "
                    f"{result.redacted_lines} redacted lines"
                    + ("" if result.rule is None else f", triage: {result.rule}")
                    + "\n"
                )
            _write_totals(*totals)
            _write_record_counts(scanned.candidates)
            if totals[3]:
                sys.stdout.write(f"Redacted by detector: {_format_counts(totals[4])}\n")
            for failure in failures:
                sys.stderr.write(f"{_failure_text(failure)}\n")
            for warning in selection.warnings:
                sys.stderr.write(f"sync: warning: {warning}\n")
            return 1 if failures else 0
    except (OSError, UnicodeError, KbError) as error:
        raise KbError(f"sync: dry-run failed: {error}") from None


def scan_transcripts(
    environ: Mapping[str, str], root: Path | None = None, *, store: bool = False
) -> ScanResult:
    """Read isolated Claude, Codex, Goose, and Antigravity transcripts once and parse snapshots.

    With root, a Claude, Codex, or Antigravity transcript whose size and modification time match
    the cache reuses its stored session, which has no message text (see kb.transcript_cache). The
    cache is written only when store is true, so a read-only command leaves the content root alone.
    """
    cache = None if root is None else transcript_cache.Cache.load(root)
    candidates: list[harvest.Candidate] = []
    failures: list[Failure] = []
    claude_root = _store_root(environ, "CLAUDE_CONFIG_DIR", ".claude") / "projects"
    for project in sorted(claude_root.glob("*")):
        if not project.is_dir():
            continue
        for path in sorted(project.glob("*.jsonl")):
            _read_candidate(path, failures, candidates, "claude-code", cache=cache)
        for session_directory in sorted(project.iterdir()):
            if not session_directory.is_dir():
                continue
            for path in sorted((session_directory / "subagents").glob("agent-*.jsonl")):
                _read_candidate(
                    path,
                    failures,
                    candidates,
                    "claude-code",
                    session_directory.name,
                    cache=cache,
                )
    codex_root = _store_root(environ, "CODEX_HOME", ".codex") / "sessions"
    for path in sorted(codex_root.rglob("rollout-*.jsonl")):
        _read_candidate(path, failures, candidates, "codex", cache=cache)
    goose_root = goose_sessions(environ, sys.platform, Path.home())
    try:
        snapshots = goose.read(goose_root)
    except goose.DatabaseError as error:
        failures.append(Failure("goose", f"cannot read session database: {error}"))
    else:
        candidates.extend(harvest.Candidate(item.session, item.updated) for item in snapshots)
    antigravity_root = _store_root(environ, "ANTIGRAVITY_APP_DATA_DIR", ".gemini/antigravity")
    antigravity_meta, antigravity_error = antigravity.read_metadata(antigravity_root)
    if antigravity_error is not None:
        failures.append(
            Failure("antigravity", f"cannot read conversation summaries: {antigravity_error}")
        )
    for session_id, path in antigravity.transcript_paths(antigravity_root):
        metadata = antigravity_meta.get(session_id, antigravity.NO_METADATA)
        _read_candidate(
            path,
            failures,
            candidates,
            "antigravity",
            metadata.parent_session,
            project=metadata.project,
            session_id=session_id,
            cache=cache,
        )
    if cache is not None and store:
        cache.save()
    return ScanResult(_with_thread_context(candidates), tuple(failures))


def _with_thread_context(candidates: Sequence[harvest.Candidate]) -> tuple[harvest.Candidate, ...]:
    """Give each segment the context of its thread and of the segments before it.

    A Codex segment rollout continues its thread's history without repeating it, so the
    segment's own file does not show that the thread is delegated, a curation run, or
    excluded from harvest. Each segment takes the thread's parent, exclusion, and invoked
    skills, and the skills invoked in earlier segments, in the order the segments started.
    """
    threads = {
        (candidate.session.app, candidate.session.id): candidate.session
        for candidate in candidates
        if candidate.session.id is not None and candidate.session.continues is None
    }
    segments: dict[tuple[App, str], list[Session]] = {}
    for candidate in candidates:
        session = candidate.session
        if session.id is not None and session.continues is not None:
            segments.setdefault((session.app, session.continues), []).append(session)
    linked: dict[tuple[App, str | None], Session] = {}
    for key, thread_segments in segments.items():
        for segment in _linked_segments(threads.get(key), thread_segments):
            linked[(segment.app, segment.id)] = segment
    return tuple(
        replace(candidate, session=linked[(candidate.session.app, candidate.session.id)])
        if (candidate.session.app, candidate.session.id) in linked
        else candidate
        for candidate in candidates
    )


def _linked_segments(thread: Session | None, segments: Sequence[Session]) -> list[Session]:
    """The segments in start order, each carrying the context of the thread and earlier segments."""
    invoked = [] if thread is None else list(thread.invoked)
    parent_session = None if thread is None else thread.parent_session
    skip_harvest = thread is not None and thread.skip_harvest
    linked: list[Session] = []
    for segment in sorted(segments, key=_segment_start):
        add_invoked(invoked, segment.invoked)
        parent_session = parent_session or segment.parent_session
        skip_harvest = skip_harvest or segment.skip_harvest
        linked.append(
            replace(
                segment,
                invoked=tuple(invoked),
                parent_session=segment.parent_session or parent_session,
                skip_harvest=skip_harvest,
            )
        )
    return linked


def _segment_start(segment: Session) -> tuple[datetime, str]:
    """When a segment started: its first message, else its latest record; then its ID."""
    first = min((message.timestamp for message in segment.messages), default=None)
    start = first or segment.latest_timestamp or datetime.max.replace(tzinfo=UTC)
    return start, segment.id or ""


def _read_candidate(
    path: Path,
    failures: list[Failure],
    candidates: list[harvest.Candidate],
    app: App,
    parent_session: str | None = None,
    *,
    project: str = "",
    session_id: str | None = None,
    cache: transcript_cache.Cache | None = None,
) -> None:
    """Read one transcript and add its parsed session or a redacted failure reason.

    A session from the cache has no message text, and its candidate names the file, which
    harvest reads again if it writes that session. The file's status is read before its text,
    so a file that changes during the read has a stale stored identity and is parsed again by
    the next scan.
    """
    label = session_id or _session_label(path)
    source: Path | None = None
    try:
        status = path.stat()
        modified = datetime.fromtimestamp(status.st_mtime, UTC)
        session = None if cache is None else cache.session(str(path), status)
        if session is None:
            session = _parse_transcript(
                path, app, parent_session, project=project, session_id=session_id
            )
            if cache is not None:
                cache.add(str(path), status, session)
        else:
            if app == "antigravity" and (
                session.project != project or session.parent_session != parent_session
            ):
                session = replace(session, project=project, parent_session=parent_session)
                if cache is not None:
                    cache.add(str(path), status, session)
            source = path
    except UnicodeDecodeError:
        failures.append(Failure(label, "transcript is not UTF-8"))
        return
    except OSError as error:
        failures.append(Failure(label, f"cannot read transcript: {error.strerror}"))
        return
    if session.id is None:
        failures.append(Failure(label, "no filename-matching session metadata"))
        return
    candidates.append(harvest.Candidate(session, modified, source))


def _parse_transcript(
    path: Path,
    app: App,
    parent_session: str | None,
    *,
    project: str = "",
    session_id: str | None = None,
) -> Session:
    """Parse one Claude, Codex, or Antigravity transcript file, with its message text.

    Raises UnicodeDecodeError or OSError when the file cannot be read.
    """
    text = path.read_text(encoding="utf-8")
    if app == "claude-code":
        return claude.parse(text, path.stem, parent_session)
    if app == "antigravity":
        return antigravity.parse(
            text,
            session_id or antigravity.session_id_for_path(path),
            parent_session,
            project,
        )
    return codex.parse(text, path.name)


def _hydrated(
    selection: harvest.Selection, candidates: Sequence[harvest.Candidate]
) -> tuple[harvest.Selection, tuple[Failure, ...]]:
    """Give each plan from a cached session the message text that its transcript holds.

    A cached session has no text, so a plan built from one is rebuilt from the transcript. Only
    the sessions that harvest writes are read again. A transcript that no longer holds a planned
    message changed after the scan, so its plan is left out, and the next run harvests it again.
    """
    sources = {
        (candidate.session.app, candidate.session.id): candidate.source
        for candidate in candidates
        if candidate.source is not None
    }
    if not sources:
        return selection, ()
    plans: list[harvest.HarvestPlan] = []
    failures: list[Failure] = []
    for plan in selection.plans:
        source = sources.get((plan.session.app, plan.session.id))
        if source is None:
            plans.append(plan)
            continue
        label = plan.session.id or "unknown"
        try:
            full = _parse_transcript(
                source,
                plan.session.app,
                plan.session.parent_session,
                project=plan.session.project,
                session_id=plan.session.id,
            )
        except UnicodeDecodeError:
            failures.append(Failure(label, "transcript is not UTF-8"))
            continue
        except OSError as error:
            failures.append(Failure(label, f"cannot read transcript: {error.strerror}"))
            continue
        if full.skip_harvest:
            continue
        by_id = {message.id: message for message in full.messages}
        if any(message.id not in by_id for message in plan.messages):
            failures.append(Failure(label, "transcript changed after it was scanned"))
            continue
        messages = tuple(by_id[message.id] for message in plan.messages)
        # The scanned session carries external and thread metadata, which one file may not hold.
        full = replace(
            full,
            invoked=plan.session.invoked,
            parent_session=plan.session.parent_session,
            project=full.project or plan.session.project,
        )
        plans.append(harvest.HarvestPlan(full, plan.part, messages, plan.forked_from))
    return replace(selection, plans=tuple(plans)), tuple(failures)


def _store_root(environ: Mapping[str, str], name: str, default: str) -> Path:
    """The configured transcript root or its host-specific home-directory default."""
    value = environ.get(name, "")
    return Path(value).expanduser() if value else Path.home() / default


def _session_label(path: Path) -> str:
    """A filename-derived identifier safe to report before a file has parsed."""
    stem = path.stem
    return stem.removeprefix("rollout-") if stem.startswith("rollout-") else stem


def _harvest_state(
    records: Sequence[harvest.HarvestRecord],
    candidates: Sequence[harvest.Candidate],
    host: str,
    former_hosts: frozenset[str],
) -> harvest.HarvestState:
    """This machine's harvest state, counting records from its former names."""
    return harvest.reconstruct_state(
        records, _sessions(candidates), host, former_hosts=former_hosts
    )


def _sessions(candidates: Sequence[harvest.Candidate]) -> tuple[Session, ...]:
    """The parsed sessions represented by scanned candidates."""
    return tuple(candidate.session for candidate in candidates)


def _head_records(root: Path) -> tuple[harvest.HarvestRecord, ...]:
    """Read transcript observation front matter from HEAD, never from the worktree or index."""
    prefix = git_paths.repository_prefix(root, "sync")
    pending = git_paths.to_repository_path(PENDING, prefix)
    archived = git_paths.to_repository_path(ARCHIVED, prefix)
    tree = git.run_bytes(
        root, "ls-tree", "-r", "-z", "--full-tree", "HEAD", "--", pending, archived, input_bytes=b""
    )
    if tree.returncode != 0:
        detail = tree.stderr.decode("utf-8", errors="replace").rstrip("\n")
        raise KbError(f"cannot list committed observations: {detail}")
    entries: list[tuple[str, str]] = []
    for entry in tree.stdout.split(b"\0"):
        if not entry:
            continue
        metadata, encoded_path = entry.split(b"\t", 1)
        _mode, kind, object_id = metadata.decode("ascii").split()
        if kind != "blob" or not encoded_path.endswith(b".md"):
            continue
        try:
            repository_relative = encoded_path.decode("utf-8")
        except UnicodeDecodeError:
            continue
        relative = git_paths.to_content_path(repository_relative, prefix)
        if relative == ".." or relative.startswith("../"):
            raise KbError(
                f"committed observation is outside the content root: {repository_relative}"
            )
        entries.append((object_id, relative))
    if not entries:
        return ()
    batch = git.run_bytes(
        root,
        "cat-file",
        "--batch",
        input_bytes="".join(f"{oid}\n" for oid, _ in entries).encode("utf-8"),
    )
    if batch.returncode != 0:
        detail = batch.stderr.decode("utf-8", errors="replace").rstrip("\n")
        raise KbError(f"cannot read committed observations: {detail}")
    records: list[harvest.HarvestRecord] = []
    cursor = 0
    for _, relative in entries:
        header_end = batch.stdout.find(b"\n", cursor)
        if header_end < 0:
            raise KbError("git cat-file returned a truncated observation batch")
        header = batch.stdout[cursor:header_end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise KbError("git cat-file returned an invalid observation header")
        size = int(header[2])
        cursor = header_end + 1
        content = batch.stdout[cursor : cursor + size]
        if len(content) != size:
            raise KbError("git cat-file returned a truncated observation")
        cursor += size
        if batch.stdout[cursor : cursor + 1] != b"\n":
            raise KbError("git cat-file returned an invalid observation separator")
        cursor += 1
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            continue
        front = model.parse_front_matter(relative, text)
        if front.scalar("source") != "session-transcript" or front.scalar("host") is None:
            continue
        record = _record_from_document(model.parse(relative, text))
        if record is not None:
            records.append(record)
    return tuple(records)


def _record_from_document(document: model.Document) -> harvest.HarvestRecord | None:
    """Extract an observation state record when the relevant fields have supported shapes."""
    metadata = meta.TranscriptMeta.read(document)
    if metadata.source != "session-transcript" or metadata.host is None:
        return None
    message_ids = document.front.get("message_ids")
    if message_ids is not None and (
        not isinstance(message_ids, tuple)
        or not message_ids
        or not all(message_ids)
        or len(set(message_ids)) != len(message_ids)
        or message_ids[0] != metadata.first_message
        or message_ids[-1] != metadata.last_message
        or len(message_ids) != sum(section.level == 2 for section in document.sections)
    ):
        raise KbError(f"sync: invalid message_ids in committed observation {document.path}")
    return metadata


def recover(
    root: Path, git_directory: Path, host: str, *, former_hosts: frozenset[str] = frozenset()
) -> None:
    """Undo interrupted harvests and triage moves, and empty kb-tmp.

    In pending, every uncommitted transcript from this host is a harvest leftover. In the
    archive, an uncommitted transcript with a triage field is one of two things. When HEAD
    holds a pending file of the same name, it is an interrupted triage move, from any host:
    the pending file is restored and the copy removed. Otherwise it is a harvest leftover, and
    this host's are removed. Curation's uncommitted archives carry curation_batch and stay.
    A transcript from one of former_hosts, earlier names of this machine, is this host's.
    """
    hosts = former_hosts | {host}
    pending = fixed_directory(root, PENDING, command="sync", create=False, optional=True)
    archived = fixed_directory(root, ARCHIVED, command="sync", create=False, optional=True)
    scratch_directory = git_directory / TMP
    if scratch_directory.is_symlink():
        raise KbError(f"temporary directory is a symlink: {scratch_directory}")
    _empty_directory(scratch_directory)
    prefix = git_paths.repository_prefix(root, "sync")
    if pending is not None:
        _remove_uncommitted(root, prefix, PENDING, _transcripts(root, pending, hosts))
    files = [] if archived is None else _files(root, archived)
    if not files:
        return
    committed = _committed_paths(root, prefix, ARCHIVED)
    pending_committed: set[str] | None = None
    leftovers: list[tuple[Path, str]] = []
    for path, relative in files:
        if relative in committed:
            continue
        document = _read(path, relative)
        if not _is_triaged(document):
            continue
        if pending_committed is None:
            pending_committed = _committed_paths(root, prefix, PENDING)
        original = f"{PENDING}/{path.name}"
        if original in pending_committed:
            _undo_move(root, path, relative, original)
        elif document is not None and document.scalar("host") in hosts:
            leftovers.append((path, relative))
    _remove_uncommitted(root, prefix, ARCHIVED, leftovers, committed)


def _undo_move(root: Path, path: Path, relative: str, original: str) -> None:
    """Restore a moved pending file from HEAD, then unstage and delete its archive copy."""
    restore = ("reset", "-q", "--") if (root / original).is_file() else ("checkout", "HEAD", "--")
    restored = git.run(root, *restore, original)
    if restored.returncode != 0:
        raise KbError(f"cannot restore interrupted triage move {original}")
    unstaged = git.run(root, "rm", "-q", "--cached", "--ignore-unmatch", "--", relative)
    if unstaged.returncode != 0:
        raise KbError(f"cannot unstage interrupted triage copy {relative}")
    path.unlink(missing_ok=True)


def _files(root: Path, directory: Path) -> list[tuple[Path, str]]:
    """The regular Markdown files directly in directory, with content-relative paths."""
    return [
        (path, path.relative_to(root).as_posix())
        for path in sorted(directory.glob("*.md"))
        if not path.is_symlink() and path.is_file()
    ]


def _read(path: Path, relative: str) -> model.Document | None:
    """Parse one observation, or None when it cannot be read."""
    try:
        return model.parse(relative, path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None


def _is_transcript(document: model.Document | None, hosts: frozenset[str]) -> bool:
    return (
        document is not None
        and document.scalar("source") == "session-transcript"
        and document.scalar("host") in hosts
    )


def _transcripts(root: Path, directory: Path, hosts: frozenset[str]) -> list[tuple[Path, str]]:
    """The transcript observations from hosts directly in directory."""
    return [
        (path, relative)
        for path, relative in _files(root, directory)
        if _is_transcript(_read(path, relative), hosts)
    ]


def _is_triaged(document: model.Document | None) -> bool:
    """Whether an archived file is a triaged transcript, not a curation archive."""
    return (
        document is not None
        and document.scalar("source") == "session-transcript"
        and document.scalar(triage.FIELD) is not None
        and "curation_batch" not in document.front
    )


def _remove_uncommitted(
    root: Path,
    prefix: str,
    directory: str,
    candidates: Sequence[tuple[Path, str]],
    committed: set[str] | None = None,
) -> None:
    """Unstage and delete each candidate that HEAD does not hold."""
    if not candidates:
        return
    if committed is None:
        committed = _committed_paths(root, prefix, directory)
    for path, relative in candidates:
        if relative in committed:
            continue
        unstaged = git.run(root, "rm", "-q", "--cached", "--ignore-unmatch", "--", relative)
        if unstaged.returncode != 0:
            raise KbError(f"cannot unstage interrupted observation {relative}")
        path.unlink(missing_ok=True)


def _committed_paths(root: Path, prefix: str, directory: str) -> set[str]:
    """The content-relative paths under directory in a successfully inspected HEAD tree."""
    repository_directory = git_paths.to_repository_path(directory, prefix)
    tree = git.run_bytes(
        root,
        "ls-tree",
        "-r",
        "-z",
        "--full-tree",
        "HEAD",
        "--",
        repository_directory,
        input_bytes=b"",
    )
    if tree.returncode != 0:
        detail = tree.stderr.decode("utf-8", errors="replace").rstrip("\n")
        raise KbError(f"cannot inspect committed observation paths: {detail}")
    paths: set[str] = set()
    for entry in tree.stdout.split(b"\0"):
        if not entry:
            continue
        _metadata, encoded_path = entry.split(b"\t", 1)
        repository_relative = os.fsdecode(encoded_path)
        relative = git_paths.to_content_path(repository_relative, prefix)
        if relative == ".." or relative.startswith("../"):
            raise KbError(
                f"committed observation is outside the content root: {repository_relative}"
            )
        paths.add(relative)
    return paths


def _empty_directory(path: Path) -> None:
    """Remove each file or directory directly inside path without following symlinks."""
    if path.is_symlink():
        path.unlink()
        return
    if not path.exists():
        return
    if not path.is_dir():
        path.unlink()
        return
    for child in path.iterdir():
        if child.is_symlink() or child.is_file():
            child.unlink()
        elif child.is_dir():
            shutil.rmtree(child)


@contextmanager
def _scanner_workspace(git_directory: Path, *, standalone: bool) -> Iterator[Path]:
    """Yield private scratch; dry-runs keep it outside Git, writers use shared scratch."""
    if standalone:
        with tempfile.TemporaryDirectory(prefix="sync-") as directory:
            yield Path(directory)
        return

    scratch_path = git_directory / TMP
    if scratch_path.is_symlink():
        raise KbError(f"{scratch_path} must not be a symbolic link")
    scratch_directory = scratch.shared_directory(git_directory, "sync")
    with tempfile.TemporaryDirectory(prefix="sync-", dir=scratch_directory) as directory:
        yield Path(directory)


def _write_selection(
    root: Path,
    plans: Sequence[harvest.HarvestPlan],
    scan_directory: Path,
    host: str,
    now: datetime,
) -> tuple["WriteResult", int, int, int, dict[str, int]]:
    """Prepare selected observations, commit their paths once, and report failures."""
    prepared: list[tuple[harvest.HarvestPlan, Prepared]] = []
    failures: list[str] = []
    for plan in plans:
        result = _prepare(plan, scan_directory, host, now)
        if result.reason is not None:
            failures.append(_failure_text(Failure(plan.session.id or "unknown", result.reason)))
        else:
            prepared.append((plan, result))
    paths: list[str] = []
    for plan, result in prepared:
        assert result.text is not None
        directory = PENDING if result.rule is None else ARCHIVED
        try:
            path = _publish(root, scan_directory, result.text, now, directory)
        except (OSError, UnicodeError, KbError) as error:
            failures.append(_failure_text(Failure(plan.session.id or "unknown", str(error))))
            cleanup_error = _remove_paths(root, paths)
            if cleanup_error is not None:
                failures.append(cleanup_error)
            return WriteResult(0, tuple(failures)), 0, 0, 0, {}
        paths.append(path)
    warning: str | None = None
    if paths:
        commit_error, warning = _commit_observations(root, paths)
        if commit_error is not None:
            failures.append(commit_error)
            return WriteResult(0, tuple(failures)), 0, 0, 0, {}
    detector_counts: dict[str, int] = {}
    for _, result in prepared:
        for detector, count in result.redacted_by_detector.items():
            detector_counts[detector] = detector_counts.get(detector, 0) + count
    triaged = sum(result.rule is not None for _, result in prepared)
    return (
        WriteResult(len(paths), tuple(failures), warning, triaged),
        sum(result.messages for _, result in prepared),
        sum(result.byte_count for _, result in prepared),
        sum(result.redacted_lines for _, result in prepared),
        detector_counts,
    )


@dataclass(frozen=True)
class WriteResult:
    """The count committed in one harvest transaction, its skipped sessions, and its warning."""

    count: int
    failures: tuple[str, ...]
    warning: str | None = None
    triaged: int = 0


def _prepare(plan: harvest.HarvestPlan, scan_directory: Path, host: str, now: datetime) -> Prepared:
    """Redact user content, validate it, and render one planned observation."""
    rule = triage.for_session(plan.session)
    _, title, excerpt = title_candidates(plan.messages)
    detector_lines: dict[str, set[ContentLine | str]] = {}
    if excerpt is not None:
        title_findings = secrets.findings(scan_directory, excerpt)
        title, title_redacted = title_after_scan(plan.messages, title_findings)
        if title_redacted:
            _record_detector_lines(detector_lines, title_findings, (), "title")
    else:
        title_redacted = 0

    messages = plan.messages
    findings_remaining: list[tuple[str, int]] = []
    for _ in range(REDACTION_PASSES):
        scanned_text, locations = scan_text(messages)
        findings = secrets.findings(scan_directory, scanned_text) if scanned_text else []
        if not findings:
            findings_remaining = []
            break
        _record_detector_lines(detector_lines, findings, locations)
        messages, _ = redact_messages(messages, findings, locations)
        findings_remaining = findings
    else:
        scanned_text, locations = scan_text(messages)
        findings_remaining = secrets.findings(scan_directory, scanned_text) if scanned_text else []
        if findings_remaining:
            _record_detector_lines(detector_lines, findings_remaining, locations)

    if findings_remaining:
        detector_names = sorted({kind for kind, _ in findings_remaining})
        return Prepared(
            None,
            "possible secrets remain after three redaction passes ("
            + ", ".join(detector_names)
            + ")",
            len(messages),
            _detector_counts(detector_lines),
        )

    try:
        text = render_observation(
            plan.session, messages, plan.part, host, now, plan.forked_from, title, rule
        )
    except (ValueError, OverflowError) as error:
        return Prepared(
            None, f"invalid observation: {error}", len(messages), _detector_counts(detector_lines)
        )
    invalid = validate_observation(
        text, plan.session, messages, plan.part, host, now, plan.forked_from, title, rule
    )
    if invalid:
        return Prepared(
            None,
            "observation validation failed: " + ", ".join(invalid),
            len(messages),
            _detector_counts(detector_lines),
        )
    return Prepared(text, None, len(messages), _detector_counts(detector_lines), rule)


def _record_detector_lines(
    counts: dict[str, set[ContentLine | str]],
    findings: Sequence[tuple[str, int]],
    locations: Sequence[ContentLine],
    title: str | None = None,
) -> None:
    """Count each redacted message line once by its first detector."""
    seen: set[ContentLine | str] = set()
    for detector, line_number in findings:
        if title is not None:
            location: ContentLine | str = title
        else:
            index = line_number - 1
            if not 0 <= index < len(locations):
                continue
            location = locations[index]
        if location in seen or any(location in known for known in counts.values()):
            continue
        seen.add(location)
        counts.setdefault(detector, set()).add(location)


def _detector_counts(counts: Mapping[str, set[ContentLine | str]]) -> dict[str, int]:
    """Convert detector locations to line counts."""
    return {detector: len(locations) for detector, locations in counts.items()}


def _publish(
    root: Path, scan_directory: Path, text: str, now: datetime, directory: str = PENDING
) -> str:
    """Publish a temporary observation in directory without replacing a target.

    Returns its content path.
    """
    target = fixed_directory(root, directory, command="sync", create=True)
    assert target is not None
    # The scanned observation is hard-linked into content, so it takes the umask's mode.
    temporary = scratch.create_file(
        scan_directory, "observation-", ".md", text.encode("utf-8"), mode=0o666
    )
    try:
        for _ in range(MAX_NAME_TRIES):
            name = observation.file_name(now, os.urandom(4).hex())
            destination = target / name
            if destination.exists():
                continue
            try:
                os.link(temporary, destination)
            except FileExistsError:
                continue
            return f"{directory}/{name}"
        raise KbError(f"no free file name in {directory}")
    finally:
        temporary.unlink(missing_ok=True)


def _commit_observations(root: Path, paths: Sequence[str]) -> tuple[str | None, str | None]:
    """Commit this run's paths, reconciling a reported or raised commit failure first.

    Returns (failure, warning); at most one is set. The warning reports a commit that exists
    although the commit command exited nonzero.
    """
    subject = f"Observe: {len(paths)} session transcript(s)"
    try:
        previous_head, files = commit.save_new_files(root, paths, "sync")
    except KbError as error:
        return f"sync: cannot save commit state: {error}", None

    def inspect() -> commit.Inspection:
        """Count the batch as committed only when every file is proven in the new commit."""
        return commit.inspect(
            lambda: commit.prove_new_files(
                root,
                commit.identify(root, previous_head, subject, allow_unborn=previous_head is None),
                files,
            ),
            fallback=DISAGREEING_PATHS,
        )

    try:
        staged = git.run(root, "add", "--", *paths)
        if staged.returncode != 0:
            detail = staged.stderr.rstrip("\n")
            inspection = inspect()
            failure = _finish_failed_observation_commit(
                root,
                paths,
                inspection.outcome,
                _observation_failure_detail(detail, inspection.detail, inspection.outcome),
            )
            return failure, None

        committed = git.run(root, "commit", "-q", "-m", subject, "--", *paths)
        if committed.returncode == 0:
            return None, None
        detail = committed.stderr.rstrip("\n")
        inspection = inspect()
        if inspection.outcome == "committed":
            return None, commit.committed_with_error(detail)
        failure = _finish_failed_observation_commit(
            root,
            paths,
            inspection.outcome,
            _observation_failure_detail(detail, inspection.detail, inspection.outcome),
        )
        return failure, None
    except BaseException as error:
        inspection = inspect()
        if inspection.outcome == "committed":
            raise
        if inspection.outcome == "unknown":
            raise KbError(_uncertain(paths, inspection.detail)) from error
        cleanup_error = _remove_paths(root, paths)
        if cleanup_error is not None:
            raise KbError(f"{cleanup_error}; original failure: {error}") from error
        raise


def _finish_failed_observation_commit(
    root: Path, paths: Sequence[str], outcome: str, detail: str
) -> str | None:
    """Preserve uncertain or committed batches; remove files only after proving no commit."""
    if outcome == "committed":
        return None
    if outcome == "unknown":
        return _uncertain(paths, detail)
    failure = f"sync: commit failed: {detail}" if detail else "sync: commit failed"
    cleanup_error = _remove_paths(root, paths)
    return f"{failure}; {cleanup_error}" if cleanup_error is not None else failure


def _observation_failure_detail(reported: str, inspection: str, outcome: str) -> str:
    """Keep the old failure text when confirmed, and retain both clues when uncertain."""
    if outcome == "failed":
        return reported
    if reported and inspection:
        return f"{reported}; {inspection}"
    return reported or inspection


def _uncertain(paths: Sequence[str], detail: str) -> str:
    """Tell the operator which files were retained because Git's outcome is unclear."""
    return commit.uncertain_message("sync", ", ".join(paths), "files and index", detail)


def _remove_paths(root: Path, paths: Sequence[str]) -> str | None:
    """Unstage all transaction paths before deleting any of their published files."""
    detail = commit.unstage(root, paths, method="remove")
    if detail is not None:
        return commit.rollback_failed("sync", paths, detail)
    failures: list[str] = []
    for relative in paths:
        try:
            (root / relative).unlink(missing_ok=True)
        except OSError as error:
            failures.append(f"{relative}: {error}")
    if not failures:
        return None
    return (
        "sync: rollback could not remove "
        + ", ".join(failures)
        + "; inspect Git status before retrying"
    )


def _totals(
    prepared: Sequence[tuple[harvest.HarvestPlan, Prepared]],
) -> tuple[int, int, int, int, dict[str, int]]:
    """Add session, message, byte, and redaction counts for rendered plans."""
    detectors: dict[str, int] = {}
    for _, result in prepared:
        for detector, count in result.redacted_by_detector.items():
            detectors[detector] = detectors.get(detector, 0) + count
    return (
        len(prepared),
        sum(result.messages for _, result in prepared),
        sum(result.byte_count for _, result in prepared),
        sum(result.redacted_lines for _, result in prepared),
        detectors,
    )


def _write_totals(
    sessions: int, messages: int, bytes_count: int, redacted: int, _: Mapping[str, int]
) -> None:
    """Print the dry-run aggregate line."""
    sys.stdout.write(
        f"Totals: {sessions} sessions, {messages} messages, {bytes_count} bytes, "
        f"{redacted} redacted lines\n"
    )


def _write_record_counts(candidates: Sequence[harvest.Candidate]) -> None:
    """Report malformed records and duplicate IDs discarded by the host parsers."""
    malformed = sum(candidate.session.malformed_lines for candidate in candidates)
    duplicates = sum(candidate.session.duplicate_ids for candidate in candidates)
    if malformed or duplicates:
        sys.stdout.write(
            f"Skipped transcript records: {malformed} malformed line(s), "
            f"{duplicates} duplicate message ID(s)\n"
        )


def _format_counts(counts: Mapping[str, int]) -> str:
    """Format detector counts without exposing any matching text."""
    return ", ".join(f"{name}: {counts[name]}" for name in sorted(counts))


def _failure_text(failure: Failure) -> str:
    """Format a skipped-session message with no transcript content."""
    return f"sync: skipped session {failure.session}: {failure.reason}"


def _sync_remote(
    root: Path, status: RemoteStatus, no_push: bool
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Integrate with origin and return the lines kb sync prints and the errors it reports."""
    result = remote.integrate(root, status, push=not no_push)
    actions: list[str] = []
    if result.pulled:
        actions.append(f"Pulled: {result.pulled} commit(s)")
    if result.pushed:
        actions.append(f"Pushed: {result.pushed} commit(s)")
    if result.already_in_sync:
        actions.append(f"Already in sync with origin/{status.branch}.")
    return tuple(actions), result.errors
