"""Tests for the threads that a T3 Code agent starts in another agent's host."""

import json
import os
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kb import harvest, transcript_scan, triage
from kb.hosts import antigravity

Envelope = Callable[[str], str]
LATER = datetime(2030, 1, 1, tzinfo=UTC)
AGENT_NOTE = '[T3 Code: the agent in T3 thread "mcp:31f1d5c4" sent this message, not the user.]'
LINKED_NOTE = (
    '[T3 Code: the agent in T3 thread "mcp:31f1d5c4" on linked environment "orange"'
    " sent this message, not the user.]"
)
TOOLS_NOTE = (
    "[T3 Code: this message came through T3 Code's tools, not from the user typing in this chat.]"
)
SCHEDULED_NOTE = (
    '[T3 Code: scheduled task "weekly" sent this prompt, not the user typing in this chat.]'
)

RUNTIME = (
    "<runtime_info>In case you're asked: you are running in T3 Code through the Antigravity"
    " harness.</runtime_info>\nUse `t3_feedback` only when the user asks you to send T3 feedback."
)


def instructions_first(prompt: str) -> str:
    """The first Antigravity prompt of a thread, as T3 Code 0.1.18 writes it."""
    return (
        "<t3_code_instructions>\n## T3 Code orchestration\n\nUse `delegate_task`.\n"
        f"</t3_code_instructions>\n\n<user_request>\n{prompt}\n</user_request>{RUNTIME}"
    )


def request_first(prompt: str) -> str:
    """The same prompt, as T3 Code's source writes it after 0.1.18."""
    return (
        f"<user_request>\n{prompt}\n</user_request>\n\n<t3_code_instructions>\n"
        "## T3 Code orchestration\n\nUse `delegate_task`.\n\n[T3 Code 0123456789abcdef]\n"
        f"</t3_code_instructions>\n{RUNTIME}"
    )


def claude_records(*prompts: str) -> str:
    records = [
        {
            "type": "user",
            "uuid": f"message-{index}",
            "timestamp": f"2026-12-27T20:0{index}:00Z",
            "cwd": "/work",
            "entrypoint": "t3-code",
            "message": {"role": "user", "content": prompt},
        }
        for index, prompt in enumerate(prompts)
    ]
    return "".join(json.dumps(record) + "\n" for record in records)


def codex_records(prompt: str, thread: str = "thread") -> str:
    records = [
        {
            "type": "session_meta",
            "timestamp": "2026-12-27T20:00:00Z",
            "payload": {"id": thread, "cwd": "/work"},
        },
        {
            "type": "response_item",
            "timestamp": "2026-12-27T20:00:01Z",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": prompt}],
            },
        },
    ]
    return "".join(json.dumps(record) + "\n" for record in records)


def antigravity_records(prompt: str) -> str:
    record = {
        "step_index": 0,
        "source": "USER_EXPLICIT",
        "type": "USER_INPUT",
        "status": "DONE",
        "created_at": "2026-12-27T20:00:00Z",
        "content": f"<USER_REQUEST>\n{prompt}\n</USER_REQUEST>",
    }
    return json.dumps(record) + "\n"


def antigravity_log(root: Path, session_id: str = "thread") -> Path:
    logs = root / "brain" / session_id / ".system_generated" / "logs"
    return logs / "transcript_full.jsonl"


def write_summaries(root: Path, session_id: str, *, non_top_level: int) -> None:
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / antigravity.SUMMARIES_DB)) as connection:
        connection.executescript(
            "DROP TABLE IF EXISTS conversation_summaries;"
            "CREATE TABLE conversation_summaries (conversation_id text, workspace_uris text,"
            " parent_conversation_id text, non_top_level numeric);"
        )
        connection.execute(
            "INSERT INTO conversation_summaries VALUES (?, '[]', '', ?)",
            (session_id, non_top_level),
        )
        connection.commit()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def environ(tmp_path: Path) -> dict[str, str]:
    return {
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
        "CODEX_HOME": str(tmp_path / "codex"),
        "GOOSE_PATH_ROOT": str(tmp_path / "goose"),
        "ANTIGRAVITY_APP_DATA_DIR": str(tmp_path / "antigravity"),
    }


@pytest.fixture
def content(tmp_path: Path) -> Path:
    """A content repository, which the transcript cache is stored for."""
    root = tmp_path / "content"
    root.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    return root


def claude_transcript(tmp_path: Path) -> Path:
    return tmp_path / "claude" / "projects" / "work" / "thread.jsonl"


@pytest.mark.parametrize("note", [AGENT_NOTE, LINKED_NOTE])
def test_a_thread_that_an_agent_started_is_delegated_in_every_host(
    environ: dict[str, str], tmp_path: Path, note: str
) -> None:
    prompt = f"{note}\n\nReview this branch."
    write(claude_transcript(tmp_path), claude_records(prompt))
    write(tmp_path / "codex" / "sessions" / "rollout-thread.jsonl", codex_records(prompt))
    write(antigravity_log(tmp_path / "antigravity"), antigravity_records(prompt))

    result = transcript_scan.scan_transcripts(environ)

    assert result.failures == ()
    assert [(c.session.app, triage.for_session(c.session)) for c in result.candidates] == [
        ("claude-code", "delegated"),
        ("codex", "delegated"),
        ("antigravity", "delegated"),
    ]


@pytest.mark.parametrize(
    "prompts",
    [
        ("Review this branch.",),
        (f"{TOOLS_NOTE}\n\nReview this branch.",),
        (f"{SCHEDULED_NOTE}\n\nReview this branch.",),
        (f"What does this line mean? {AGENT_NOTE}",),
        ("Review this branch.", f"{AGENT_NOTE}\n\nThe review is done."),
    ],
    ids=["typed", "sent by a tool", "scheduled", "quoted", "agent replies to the user's thread"],
)
def test_a_thread_that_no_agent_started_stays_in_the_queue(
    environ: dict[str, str], tmp_path: Path, prompts: tuple[str, ...]
) -> None:
    write(claude_transcript(tmp_path), claude_records(*prompts))

    (candidate,) = transcript_scan.scan_transcripts(environ).candidates

    assert triage.for_session(candidate.session) is None


def test_a_cached_delegated_thread_stays_delegated_when_harvest_reads_it_again(
    environ: dict[str, str], tmp_path: Path, content: Path
) -> None:
    # The Claude transcript holds the note. Only the database says that agy ran headless.
    write(claude_transcript(tmp_path), claude_records(f"{AGENT_NOTE}\n\nReview this branch."))
    write(antigravity_log(tmp_path / "antigravity"), antigravity_records("Review this branch."))
    write_summaries(tmp_path / "antigravity", "thread", non_top_level=1)
    transcript_scan.scan_transcripts(environ, content, store=True)

    cached = transcript_scan.scan_transcripts(environ, content)
    assert [message.text for c in cached.candidates for message in c.session.messages] == ["", ""]
    selection = harvest.select_candidates(
        cached.candidates, harvest.HarvestState({}, {}), LATER, None
    )
    hydrated, failures = transcript_scan.hydrate(selection, cached.candidates)

    assert failures == ()
    assert {plan.session.app: triage.for_session(plan.session) for plan in hydrated.plans} == {
        "antigravity": "delegated",
        "claude-code": "delegated",
    }


def test_a_cached_antigravity_session_follows_a_change_in_the_summaries(
    environ: dict[str, str], tmp_path: Path, content: Path
) -> None:
    root = tmp_path / "antigravity"
    write(antigravity_log(root), antigravity_records("Review this branch."))
    rules = []
    for non_top_level in (1, 0, 1):
        write_summaries(root, "thread", non_top_level=non_top_level)
        (candidate,) = transcript_scan.scan_transcripts(environ, content, store=True).candidates
        rules.append(triage.for_session(candidate.session))

    assert rules == ["delegated", None, "delegated"]


@pytest.mark.parametrize("envelope", [instructions_first, request_first])
@pytest.mark.parametrize(
    ("prompt", "rule"),
    [
        (f"{AGENT_NOTE}\n\nReview this branch.", "delegated"),
        ("What does <user_request>\nthis\n</user_request> mean?", None),
    ],
    ids=["delegated", "typed"],
)
def test_t3_code_instructions_are_not_part_of_an_antigravity_prompt(
    environ: dict[str, str], tmp_path: Path, envelope: Envelope, prompt: str, rule: str | None
) -> None:
    write(antigravity_log(tmp_path / "antigravity"), antigravity_records(envelope(prompt)))

    (candidate,) = transcript_scan.scan_transcripts(environ).candidates

    assert [message.text for message in candidate.session.messages] == [prompt]
    assert triage.for_session(candidate.session) == rule


def test_t3_code_runtime_text_after_a_follow_up_is_dropped_but_a_quoted_block_stays() -> None:
    follow_up = antigravity.parse(antigravity_records(f"Go on.{RUNTIME}"), "thread")
    quoted = f"Why does T3 Code send this?\n{RUNTIME}\nExplain each line."

    assert [message.text for message in follow_up.messages] == ["Go on."]
    assert [
        message.text for message in antigravity.parse(antigravity_records(quoted), "t").messages
    ] == [quoted]


def test_a_note_after_a_system_reminder_still_counts(
    environ: dict[str, str], tmp_path: Path
) -> None:
    reminder = "<system-reminder>Use the skill.</system-reminder>"
    prompt = f"{reminder}\n{AGENT_NOTE}\n\nReview this branch."
    write(claude_transcript(tmp_path), claude_records(prompt))

    (candidate,) = transcript_scan.scan_transcripts(environ).candidates

    assert triage.for_session(candidate.session) == "delegated"


def test_a_codex_segment_that_opens_with_an_agent_reply_keeps_the_threads_rule(
    environ: dict[str, str], tmp_path: Path
) -> None:
    thread = "019a0000-0000-7000-8000-000000000001"
    segment = "019a0000-0000-7000-8000-000000000002"
    sessions = tmp_path / "codex" / "sessions"
    write(sessions / f"rollout-{thread}.jsonl", codex_records("Plan this.", thread))
    write(
        sessions / f"rollout-{thread}_{segment}.jsonl",
        codex_records(f"{AGENT_NOTE}\n\nThe review is done.", thread),
    )

    result = transcript_scan.scan_transcripts(environ)

    assert len(result.candidates) == 2
    assert any(c.session.continues == thread for c in result.candidates)
    assert {triage.for_session(c.session) for c in result.candidates} == {None}


def test_a_conversation_in_two_directories_is_read_once_from_the_newest_copy(
    environ: dict[str, str], tmp_path: Path
) -> None:
    app = antigravity_log(tmp_path / "antigravity")
    cli = antigravity_log(Path.home() / ".gemini" / "antigravity-cli")
    write(app, antigravity_records("Older copy."))
    write(cli, antigravity_records("Newer copy."))
    for older, newer in ((app, cli), (cli, app)):
        os.utime(older, (1_000, 1_000))
        os.utime(newer, (2_000, 2_000))

        (candidate,) = transcript_scan.scan_transcripts(environ).candidates

        expected = "Newer copy." if newer == cli else "Older copy."
        assert [message.text for message in candidate.session.messages] == [expected]
