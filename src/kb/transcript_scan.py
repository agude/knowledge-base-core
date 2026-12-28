"""Find, parse, and cache the transcripts of every host, and read a planned session's text again.

scan_transcripts gives kb sync, kb doctor, and kb curate triage the same sessions. A session from
the cache has no message text, so hydrate reads the transcript again for each session that harvest
writes. The JSON and SQLite formats belong to kb.hosts, and choosing sessions belongs to kb.harvest.
"""

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from kb import harvest, transcript_cache
from kb.hosts import antigravity, claude, codex, goose
from kb.platform import transcript_roots
from kb.transcripts import App, Session, add_invoked, started_by_t3_code_agent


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
    roots = transcript_roots(environ, sys.platform, Path.home())
    for project in sorted(roots.claude.glob("*")):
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
    for path in sorted(roots.codex.rglob("rollout-*.jsonl")):
        _read_candidate(path, failures, candidates, "codex", cache=cache)
    try:
        snapshots = goose.read(roots.goose)
    except goose.DatabaseError as error:
        failures.append(Failure("goose", f"cannot read session database: {error}"))
    else:
        candidates.extend(harvest.Candidate(item.session, item.updated) for item in snapshots)
    conversations, summaries_errors = antigravity.read_conversations(roots.antigravity)
    failures.extend(
        Failure("antigravity", f"cannot read conversation summaries in {root}: {error}")
        for root, error in summaries_errors
    )
    for conversation in conversations:
        _read_candidate(
            conversation.path,
            failures,
            candidates,
            "antigravity",
            conversation.metadata.parent_session,
            project=conversation.metadata.project,
            delegated=conversation.metadata.delegated,
            session_id=conversation.id,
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
    delegated = thread is not None and thread.delegated
    linked: list[Session] = []
    for segment in sorted(segments, key=_segment_start):
        add_invoked(invoked, segment.invoked)
        parent_session = parent_session or segment.parent_session
        skip_harvest = skip_harvest or segment.skip_harvest
        delegated = delegated or segment.delegated
        linked.append(
            replace(
                segment,
                invoked=tuple(invoked),
                parent_session=segment.parent_session or parent_session,
                skip_harvest=skip_harvest,
                delegated=delegated,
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
    delegated: bool = False,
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
            source = path
        if app == "antigravity":
            # The summaries can change while the transcript does not, so the cache holds only
            # what the transcript says about delegation, and each scan adds the metadata.
            session = replace(
                session,
                project=project,
                parent_session=parent_session,
                delegated=session.delegated or delegated,
            )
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

    T3 Code can run any of these hosts, so its note about a delegated thread is read here.
    Raises UnicodeDecodeError or OSError when the file cannot be read.
    """
    text = path.read_text(encoding="utf-8")
    if app == "claude-code":
        session = claude.parse(text, path.stem, parent_session)
    elif app == "antigravity":
        session = antigravity.parse(
            text,
            session_id or antigravity.session_id_for_path(path),
            parent_session,
            project,
        )
    else:
        session = codex.parse(text, path.name)
    if session.continues is not None:
        # A segment starts in the middle of its thread, whose first rollout holds the note.
        return session
    return replace(session, delegated=started_by_t3_code_agent(session.messages))


def hydrate(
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
            delegated=plan.session.delegated,
            project=full.project or plan.session.project,
        )
        plans.append(harvest.HarvestPlan(full, plan.part, messages, plan.forked_from))
    return replace(selection, plans=tuple(plans)), tuple(failures)


def _session_label(path: Path) -> str:
    """A filename-derived identifier safe to report before a file has parsed."""
    stem = path.stem
    return stem.removeprefix("rollout-") if stem.startswith("rollout-") else stem
