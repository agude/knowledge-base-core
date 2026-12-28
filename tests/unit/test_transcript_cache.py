"""Tests for the transcript cache: reuse while a file is unchanged, no stored text, and writes."""

import json
import os
import pickle
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from kb import harvest, token_cache, transcript_cache, transcript_scan, triage
from kb.commands import curate_triage
from kb.hosts import claude
from kb.transcripts import Session

LINE = (
    '{"type":"user","uuid":"u","timestamp":"2026-10-26T09:00:00Z",'
    '"cwd":"/work","message":{"role":"user","content":"hi"}}\n'
)
SECOND_LINE = (
    '{"type":"user","uuid":"v","timestamp":"2026-10-26T09:01:00Z",'
    '"cwd":"/work","message":{"role":"user","content":"again"}}\n'
)
MARKED_LINE = LINE.replace('"hi"', '"private-marker"')
LATER = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    path = tmp_path / "claude" / "projects" / "demo" / "main.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(LINE, encoding="utf-8")
    return path


@pytest.fixture
def environ(tmp_path: Path, transcript: Path) -> dict[str, str]:
    return {
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
        "CODEX_HOME": str(tmp_path / "codex"),
        "GOOSE_PATH_ROOT": str(tmp_path / "goose"),
        "ANTIGRAVITY_APP_DATA_DIR": str(tmp_path / "antigravity"),
    }


@pytest.fixture
def root(tmp_path: Path) -> Path:
    content = tmp_path / "content"
    content.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=content, check=True)
    return content


@pytest.fixture
def parses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The session id of every Claude transcript that the scan parses, in order."""
    calls: list[str] = []
    original = claude.parse

    def counted(text: str, stem: str, parent: str | None) -> object:
        calls.append(stem)
        return original(text, stem, parent)

    monkeypatch.setattr(claude, "parse", counted)
    return calls


def cache_file(root: Path) -> Path:
    target = token_cache.cache_file(root, transcript_cache.CACHE_FILE)
    assert target is not None
    return target


def stored_entries(root: Path) -> dict[str, Any]:
    with cache_file(root).open("rb") as handle:
        return dict(pickle.load(handle)["entries"])


def write_entries(root: Path, entries: Mapping[str, object]) -> None:
    """Write a cache file with the current format and code version, holding entries."""
    payload = {
        "format": transcript_cache.FORMAT,
        "fingerprint": token_cache.fingerprint(),
        "entries": entries,
    }
    cache_file(root).parent.mkdir(parents=True, exist_ok=True)
    cache_file(root).write_bytes(pickle.dumps(payload))


def test_an_unchanged_transcript_is_not_parsed_again(
    root: Path, environ: dict[str, str], transcript: Path, parses: list[str]
) -> None:
    first = transcript_scan.scan_transcripts(environ, root, store=True)
    written = cache_file(root).stat().st_mtime_ns

    second = transcript_scan.scan_transcripts(environ, root, store=True)

    assert parses == ["main"]
    assert [candidate.source for candidate in second.candidates] == [transcript]
    assert second.candidates[0].session == transcript_cache.without_text(
        first.candidates[0].session
    )
    assert cache_file(root).stat().st_mtime_ns == written


def test_a_changed_transcript_is_parsed_again_when_its_size_or_mtime_changes(
    root: Path, environ: dict[str, str], transcript: Path, parses: list[str]
) -> None:
    transcript_scan.scan_transcripts(environ, root, store=True)

    transcript.write_text(LINE + SECOND_LINE, encoding="utf-8")
    parses.clear()
    grown = transcript_scan.scan_transcripts(environ, root, store=True)
    assert parses == ["main"]
    assert grown == transcript_scan.scan_transcripts(environ)

    status = transcript.stat()
    os.utime(transcript, ns=(status.st_atime_ns, status.st_mtime_ns + 1_000_000_000))
    parses.clear()
    touched = transcript_scan.scan_transcripts(environ, root, store=True)
    assert parses == ["main"]
    assert touched == transcript_scan.scan_transcripts(environ)


def test_read_only_scans_leave_the_cache_unwritten(root: Path, environ: dict[str, str]) -> None:
    result = transcript_scan.scan_transcripts(environ, root)

    assert len(result.candidates) == 1
    assert not cache_file(root).exists()


def test_read_only_scans_reuse_a_stored_cache_without_rewriting_it(
    root: Path, environ: dict[str, str], transcript: Path, parses: list[str]
) -> None:
    transcript_scan.scan_transcripts(environ, root, store=True)
    stored_size = stored_entries(root)[str(transcript)].size
    written = cache_file(root).stat().st_mtime_ns
    transcript.write_text(LINE + SECOND_LINE, encoding="utf-8")
    parses.clear()

    transcript_scan.scan_transcripts(environ, root)

    assert parses == ["main"]
    assert cache_file(root).stat().st_mtime_ns == written
    assert stored_entries(root)[str(transcript)].size == stored_size


def test_a_removed_transcript_leaves_the_cache(
    root: Path, environ: dict[str, str], transcript: Path
) -> None:
    transcript_scan.scan_transcripts(environ, root, store=True)
    assert set(stored_entries(root)) == {str(transcript)}

    transcript.unlink()
    result = transcript_scan.scan_transcripts(environ, root, store=True)

    assert result.candidates == ()
    assert stored_entries(root) == {}


def test_stored_sessions_keep_no_message_text(
    root: Path, environ: dict[str, str], transcript: Path
) -> None:
    transcript.write_text(MARKED_LINE, encoding="utf-8")

    transcript_scan.scan_transcripts(environ, root, store=True)
    rescanned = transcript_scan.scan_transcripts(environ, root, store=True)

    assert b"private-marker" not in cache_file(root).read_bytes()
    assert rescanned.candidates[0].session.messages[0].text == ""
    assert rescanned.candidates[0].session.messages[0].commands == ()


def test_a_cached_session_that_holds_text_is_replaced(
    root: Path, environ: dict[str, str], transcript: Path, parses: list[str]
) -> None:
    status = transcript.stat()
    full = claude.parse(LINE, "main", None)
    parses.clear()
    write_entries(
        root,
        {str(transcript): transcript_cache.Stored(status.st_size, status.st_mtime_ns, full)},
    )

    transcript_scan.scan_transcripts(environ, root, store=True)

    assert parses == ["main"]
    assert stored_entries(root)[str(transcript)].session.messages[0].text == ""


def test_a_cached_session_of_the_wrong_shape_is_replaced(
    root: Path, environ: dict[str, str], transcript: Path, parses: list[str]
) -> None:
    status = transcript.stat()
    write_entries(
        root,
        {
            str(transcript): transcript_cache.Stored(
                status.st_size,
                status.st_mtime_ns,
                "invalid-session",  # type: ignore[arg-type]
            )
        },
    )

    result = transcript_scan.scan_transcripts(environ, root, store=True)

    assert parses == ["main"]
    assert result == transcript_scan.scan_transcripts(environ)


def test_an_unreadable_cache_file_is_replaced(
    root: Path, environ: dict[str, str], transcript: Path, parses: list[str]
) -> None:
    cache_file(root).parent.mkdir(parents=True)
    cache_file(root).write_bytes(b"not a pickle")

    result = transcript_scan.scan_transcripts(environ, root, store=True)

    assert parses == ["main"]
    assert result == transcript_scan.scan_transcripts(environ)
    assert set(stored_entries(root)) == {str(transcript)}


def test_a_cache_of_another_shape_or_from_other_code_is_replaced(
    root: Path, environ: dict[str, str], parses: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_file(root).parent.mkdir(parents=True)
    cache_file(root).write_bytes(pickle.dumps(["not", "a", "cache"]))
    transcript_scan.scan_transcripts(environ, root, store=True)
    assert parses == ["main"]

    monkeypatch.setattr(token_cache, "fingerprint", lambda *_: "other-kb-code")
    transcript_scan.scan_transcripts(environ, root, store=True)

    assert parses == ["main", "main"]


def test_a_cached_plan_takes_its_text_from_the_transcript(
    root: Path, environ: dict[str, str], parses: list[str]
) -> None:
    transcript_scan.scan_transcripts(environ, root, store=True)
    parses.clear()
    scanned = transcript_scan.scan_transcripts(environ, root, store=True)
    assert parses == []

    selection = harvest.select_candidates(
        scanned.candidates, harvest.HarvestState({}, {}), LATER, None
    )
    hydrated, failures = transcript_scan.hydrate(selection, scanned.candidates)

    assert failures == ()
    assert [message.text for plan in hydrated.plans for message in plan.messages] == ["hi"]


def test_a_transcript_changed_after_the_scan_fails_its_cached_plan(
    root: Path, environ: dict[str, str], transcript: Path
) -> None:
    transcript_scan.scan_transcripts(environ, root, store=True)
    scanned = transcript_scan.scan_transcripts(environ, root, store=True)
    selection = harvest.select_candidates(
        scanned.candidates, harvest.HarvestState({}, {}), LATER, None
    )
    transcript.write_text(LINE.replace('"uuid":"u"', '"uuid":"w"'), encoding="utf-8")

    hydrated, failures = transcript_scan.hydrate(selection, scanned.candidates)

    assert hydrated.plans == ()
    assert [(failure.session, failure.reason) for failure in failures] == [
        ("main", "transcript changed after it was scanned")
    ]


def test_a_legacy_transcript_cache_is_left_untouched(root: Path, environ: dict[str, str]) -> None:
    legacy = root / "cache" / "transcripts.pickle"
    legacy.parent.mkdir()
    legacy.write_bytes(b"old cache")

    result = transcript_scan.scan_transcripts(environ, root, store=True)

    assert len(result.candidates) == 1
    assert cache_file(root).is_file()
    assert legacy.read_bytes() == b"old cache"


def test_a_cache_that_cannot_be_written_warns_and_the_scan_still_succeeds(
    root: Path, environ: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    directory = cache_file(root).parent
    directory.parent.mkdir(parents=True)
    directory.write_text("a file, not a directory\n", encoding="utf-8")

    result = transcript_scan.scan_transcripts(environ, root, store=True)

    assert len(result.candidates) == 1
    assert "transcript cache not written" in capsys.readouterr().err


def test_a_dry_run_triage_plan_leaves_the_cache_unwritten(
    root: Path, environ: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in environ.items():
        monkeypatch.setenv(name, value)

    curate_triage._triage_plan(root, store=False)
    assert not cache_file(root).exists()

    curate_triage._triage_plan(root, store=True)
    assert cache_file(root).is_file()


def test_a_cached_codex_segment_plan_keeps_its_threads_curation_rule(
    root: Path, environ: dict[str, str], tmp_path: Path
) -> None:
    thread = "01a25be0-41db-7982-9a51-22d7b310fc70"
    segment = f"{thread}_01a25c26-065f-7391-b412-1238ca81eaf7"
    directory = tmp_path / "codex" / "sessions" / "2026" / "12" / "09"
    directory.mkdir(parents=True)
    skill = "<skill>\n<name>curate</name>\n<path>/skills/curate/SKILL.md</path>\nBody.\n</skill>"
    for name, text in ((thread, skill), (segment, "Continue.")):
        lines = (
            {"type": "session_meta", "payload": {"id": thread}},
            {
                "type": "response_item",
                "timestamp": "2026-12-09T18:00:00Z",
                "payload": {
                    "type": "message",
                    "id": f"{name}-user",
                    "role": "user",
                    "content": [{"type": "input_text", "text": text}],
                },
            },
        )
        (directory / f"rollout-2026-12-09T10-00-00-{name}.jsonl").write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
        )
    transcript_scan.scan_transcripts(environ, root, store=True)
    scanned = transcript_scan.scan_transcripts(environ, root, store=True)
    selection = harvest.select_candidates(
        scanned.candidates, harvest.HarvestState({}, {}), LATER, None
    )

    hydrated, failures = transcript_scan.hydrate(selection, scanned.candidates)

    assert failures == ()
    plans = {plan.session.id: plan for plan in hydrated.plans if plan.session.app == "codex"}
    assert plans[segment].messages[0].text == "Continue."
    assert triage.for_session(plans[segment].session) == "curation"


def test_a_cached_antigravity_plan_hydrates_with_its_external_project_and_updates_metadata(
    root: Path, environ: dict[str, str], tmp_path: Path
) -> None:
    ag_root = tmp_path / "antigravity"
    log = ag_root / "brain" / "conv-1" / ".system_generated" / "logs" / "transcript_full.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(
        json.dumps(
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": "2026-10-25T09:00:00Z",
                "content": "<USER_REQUEST>\nHello Antigravity.\n</USER_REQUEST>",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    transcript_scan.scan_transcripts(environ, root, store=True)

    # Add subagent metadata after the transcript was cached without modifying transcript_full.jsonl.
    sub_dir = ag_root / "brain" / "parent-1" / ".system_generated" / "subagents"
    sub_dir.mkdir(parents=True)
    (sub_dir / "conv-1.json").write_text(
        json.dumps({"conversationId": "conv-1", "workspaceUris": ["file:///work/ag"]}),
        encoding="utf-8",
    )
    rescanned = transcript_scan.scan_transcripts(environ, root, store=True)
    selection = harvest.select_candidates(
        rescanned.candidates, harvest.HarvestState({}, {}), LATER, None
    )
    hydrated, failures = transcript_scan.hydrate(selection, rescanned.candidates)

    assert failures == ()
    ag_plans = [plan for plan in hydrated.plans if plan.session.app == "antigravity"]
    assert len(ag_plans) == 1
    assert ag_plans[0].session.project == "/work/ag"
    assert ag_plans[0].session.parent_session == "parent-1"
    assert ag_plans[0].messages[0].text == "Hello Antigravity."


def damaged(session: Session, field: str, value: object) -> Session:
    """A copy of session whose field holds value, or lacks the field when value is MISSING."""
    copy = replace(session)
    if value is MISSING:
        object.__delattr__(copy, field)
    else:
        object.__setattr__(copy, field, value)
    return copy


def damaged_message(session: Session, field: str, value: object) -> Session:
    message = replace(session.messages[0])
    object.__setattr__(message, field, value)
    return replace(session, messages=(message,))


MISSING = object()
NAIVE = datetime(2026, 10, 26, 9, 0)
DAMAGE: dict[str, Callable[[Session], Session]] = {
    "delegated-none": lambda session: damaged(session, "delegated", None),
    "invoked-none": lambda session: damaged(session, "invoked", None),
    "invoked-string": lambda session: damaged(session, "invoked", "curate"),
    "invoked-list": lambda session: damaged(session, "invoked", ["curate"]),
    "messages-none": lambda session: damaged(session, "messages", None),
    "messages-list": lambda session: damaged(session, "messages", list(session.messages)),
    "messages-of-strings": lambda session: damaged(session, "messages", ("text",)),
    "missing-attribute": lambda session: damaged(session, "project", MISSING),
    "naive-latest-timestamp": lambda session: damaged(session, "latest_timestamp", NAIVE),
    "naive-message-timestamp": lambda session: damaged_message(session, "timestamp", NAIVE),
    "message-text": lambda session: damaged_message(session, "text", "private-marker"),
    "message-commands": lambda session: damaged_message(session, "commands", ("private-marker",)),
    "unhashable-role": lambda session: damaged_message(session, "role", ["user"]),
}


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE.keys())
def test_an_entry_with_a_malformed_field_is_a_miss_and_a_storing_scan_replaces_it(
    root: Path,
    environ: dict[str, str],
    transcript: Path,
    parses: list[str],
    damage: Callable[[Session], Session],
) -> None:
    uncached = transcript_scan.scan_transcripts(environ)
    session = transcript_cache.without_text(uncached.candidates[0].session)
    status = transcript.stat()
    write_entries(
        root,
        {
            str(transcript): transcript_cache.Stored(
                status.st_size, status.st_mtime_ns, damage(session)
            )
        },
    )
    stored = cache_file(root).read_bytes()
    parses.clear()

    read_only = transcript_scan.scan_transcripts(environ, root)

    assert read_only == uncached
    assert parses == ["main"]
    assert cache_file(root).read_bytes() == stored

    assert transcript_scan.scan_transcripts(environ, root, store=True) == uncached
    assert stored_entries(root)[str(transcript)].session == session
    assert b"private-marker" not in cache_file(root).read_bytes()
