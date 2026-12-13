"""Unit tests for parsing Antigravity transcripts and session metadata."""

import builtins
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kb.hosts import antigravity

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "transcripts" / "antigravity"
MAIN_FIXTURE = (
    FIXTURE_ROOT / "brain" / "ag-main-1" / ".system_generated" / "logs" / "transcript_full.jsonl"
)


def jsonl(*records: object) -> str:
    return "".join(json.dumps(record) + "\n" for record in records)


def user_record(
    content: str,
    step_index: int | None = 0,
    created_at: str = "2026-10-25T09:00:00Z",
    *,
    source: str = "USER_EXPLICIT",
    status: str = "DONE",
) -> dict[str, object]:
    record: dict[str, object] = {
        "source": source,
        "type": "USER_INPUT",
        "status": status,
        "created_at": created_at,
        "content": content,
    }
    if step_index is not None:
        record["step_index"] = step_index
    return record


def planner_record(
    *,
    content: str | None = None,
    tool_calls: list[object] | None = None,
    thinking: str | None = None,
    step_index: int | None = 1,
    created_at: str = "2026-10-25T09:01:00Z",
    status: str = "DONE",
) -> dict[str, object]:
    record: dict[str, object] = {
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": status,
        "created_at": created_at,
    }
    if step_index is not None:
        record["step_index"] = step_index
    if content is not None:
        record["content"] = content
    if tool_calls is not None:
        record["tool_calls"] = tool_calls
    if thinking is not None:
        record["thinking"] = thinking
    return record


def test_parse_fixture_retains_user_text_shell_commands_and_assistant_text() -> None:
    session = antigravity.parse(
        MAIN_FIXTURE.read_text(encoding="utf-8"),
        "ag-main-1",
        project="/fixture/antigravity-project",
    )

    assert session.app == "antigravity"
    assert session.id == "ag-main-1"
    assert session.project == "/fixture/antigravity-project"
    assert session.parent_session is None
    assert session.snapshot_complete is True
    assert session.malformed_lines == 0
    assert session.duplicate_ids == 0
    assert session.latest_timestamp == datetime(2026, 10, 25, 9, 4, tzinfo=UTC)
    assert [(m.id, m.role, m.text, m.commands) for m in session.messages] == [
        ("ag-main-1-step-0", "user", "Summarize this Antigravity fixture.", ()),
        ("ag-main-1-step-1", "assistant", "", ("echo antigravity-fixture-command",)),
        ("ag-main-1-step-5", "assistant", "The Antigravity main session is done.", ()),
    ]


def test_parse_preserves_quoted_tags_inside_user_request_envelope() -> None:
    prompt = "Explain </USER_REQUEST> and <ADDITIONAL_METADATA> tags."
    wrapped = (
        f"<USER_REQUEST>\r\n{prompt}\r\n</USER_REQUEST>\r\n"
        "<ADDITIONAL_METADATA>\r\nThe current local time is: 2026-10-25T09:00:00Z.\r\n"
        "</ADDITIONAL_METADATA>\r\n"
        "<EPHEMERAL_MESSAGE>Ignore ephemeral notice.</EPHEMERAL_MESSAGE>"
    )
    session = antigravity.parse(jsonl(user_record(wrapped)), "quoted")

    assert [m.text for m in session.messages] == [prompt]


def test_parse_strips_injected_blocks_when_user_request_envelope_is_absent() -> None:
    plain = (
        "Direct prompt text.\n"
        "<ADDITIONAL_METADATA>\nLocal time.\n</ADDITIONAL_METADATA>\n"
        "<USER_SETTINGS_CHANGE>\nModel changed.\n</USER_SETTINGS_CHANGE>\n"
    )
    empty = "<USER_REQUEST>\n   \n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"
    session = antigravity.parse(
        jsonl(user_record(plain, step_index=0), user_record(empty, step_index=1)),
        "plain",
    )

    assert [(m.id, m.text) for m in session.messages] == [("plain-step-0", "Direct prompt text.")]


def test_parse_detects_opening_slash_commands_without_matching_paths_or_body_text() -> None:
    records = (
        user_record("<USER_REQUEST>\n/curate focus on networking\n</USER_REQUEST>", step_index=0),
        user_record("<USER_REQUEST>\n/usr/bin/python --version\n</USER_REQUEST>", step_index=1),
        user_record(
            "<USER_REQUEST>\nPlease run /knowledge-base next.\n</USER_REQUEST>", step_index=2
        ),
        user_record("<USER_REQUEST>\n  /curate\n</USER_REQUEST>", step_index=3),
    )
    session = antigravity.parse(jsonl(*records), "slash")

    assert session.invoked == ("curate",)


def test_parse_drops_non_explicit_user_input_and_canceled_steps_and_retains_mixed_planner() -> None:
    records = (
        user_record("Auto prompt", step_index=0, source="SYSTEM"),
        user_record("Canceled prompt", step_index=1, status="CANCELED"),
        planner_record(
            step_index=2,
            content="Running the check.",
            tool_calls=[
                {"name": "run_command", "args": {"CommandLine": "kb map"}},
                {"name": "run_command", "args": {"CommandLine": 123}},
                {"name": "run_command", "args": "not-a-dict"},
                "not-a-dict",
            ],
            thinking="Keep thinking out.",
        ),
        planner_record(step_index=3, thinking="Thinking only, no text or shell."),
        {
            "step_index": 4,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "DONE",
            "created_at": "2026-10-25T09:02:00Z",
            "content": "raw output",
        },
    )
    session = antigravity.parse(jsonl(*records), "mixed")

    assert [(m.id, m.role, m.text, m.commands) for m in session.messages] == [
        ("mixed-step-2", "assistant", "Running the check.", ("kb map",)),
    ]


def test_parse_deduplicates_retried_step_indices_and_uses_synthetic_ids_when_missing() -> None:
    records = (
        user_record("First try.", step_index=58, created_at="2026-10-25T09:00:00Z"),
        user_record("First try.", step_index=58, created_at="2026-10-25T09:00:20Z"),
        user_record("No index text.", step_index=None, created_at="2026-10-25T09:01:00Z"),
        planner_record(
            step_index=None,
            tool_calls=[{"name": "run_command", "args": {"CommandLine": "kb map"}}],
            created_at="2026-10-25T09:02:00Z",
        ),
        planner_record(
            step_index=None,
            tool_calls=[{"name": "run_command", "args": {"CommandLine": "kb map"}}],
            created_at="2026-10-25T09:02:00Z",
        ),
    )
    session = antigravity.parse(jsonl(*records), "ids")

    assert session.duplicate_ids == 1
    assert [m.text for m in session.messages[:2]] == ["First try.", "No index text."]
    assert session.messages[0].id == "ids-step-58"
    assert session.messages[0].timestamp == datetime(2026, 10, 25, 9, 0, tzinfo=UTC)
    assert len(session.messages[1].id) == 16
    assert session.messages[2].id.startswith("cmd-")
    assert session.messages[2].id.endswith("-1")
    assert session.messages[3].id.endswith("-2")
    assert session.messages[2].legacy_id is not None


def test_parse_tracks_malformed_records_and_incomplete_trailing_lines() -> None:
    text = (
        "not json\n"
        '["not", "a", "dict"]\n'
        '{"step_index":0,"source":"USER_EXPLICIT","type":"USER_INPUT","status":"DONE",'
        '"created_at":"2026-10-25T09:00:00Z","content":123}\n'
        '{"step_index":1,"source":"USER_EXPLICIT","type":"USER_INPUT","status":"DONE",'
        '"created_at":"not-a-timestamp","content":"bad time"}\n'
        '{"step_index":2,"source":"USER_EXPLICIT","type":"USER_INPUT","status":"DONE",'
        '"created_at":"2026-10-25T09:05:00Z","content":"kept"}\n'
        '{"step_index":3,"truncated":'
    )
    session = antigravity.parse(text, "partial")

    assert session.snapshot_complete is False
    assert session.malformed_lines == 4
    assert [m.text for m in session.messages] == ["kept"]

    trailing_bad_json = jsonl(user_record("ok", step_index=0)) + '{"broken"\n'
    incomplete = antigravity.parse(trailing_bad_json, "trailing")
    assert incomplete.snapshot_complete is False
    assert incomplete.malformed_lines == 0


def test_read_metadata_reads_summaries_db_and_falls_back_to_subagent_files(tmp_path: Path) -> None:
    root = tmp_path / "antigravity"
    root.mkdir()
    with closing(sqlite3.connect(root / antigravity.SUMMARIES_DB)) as connection:
        connection.executescript(
            """
            CREATE TABLE conversation_summaries (
                conversation_id text PRIMARY KEY,
                workspace_uris text NOT NULL,
                parent_conversation_id text NOT NULL DEFAULT ''
            );
            INSERT INTO conversation_summaries VALUES
                ('posix', '["file:///Users/me/My%20Project"]', ''),
                ('windows', '["file:///C:/Users/me/Work"]', ''),
                ('unc', '["file://nas/share/repo"]', ''),
                ('localhost', '["file://localhost/srv/app"]', ''),
                ('bad-uri', '["https://example.invalid/repo", "not-json"]', ''),
                ('bad-json', 'not-json', ''),
                ('empty-id', '', ''),
                ('', '["file:///ignored"]', ''),
                ('child-db', '["file:///Users/me/My%20Project"]', 'posix');
            """
        )
    sub_dir = root / "brain" / "parent-fs" / ".system_generated" / "subagents"
    sub_dir.mkdir(parents=True)
    (sub_dir / "child-fs.json").write_text(
        json.dumps({"conversationId": "child-fs", "workspaceUris": ["file:///fs/project"]}),
        encoding="utf-8",
    )
    (sub_dir / "broken.json").write_text("{broken", encoding="utf-8")

    metadata, error = antigravity.read_metadata(root)

    assert error is None
    assert metadata["posix"] == antigravity.Metadata("/Users/me/My Project", None)
    assert metadata["windows"] == antigravity.Metadata("C:/Users/me/Work", None)
    assert metadata["unc"] == antigravity.Metadata("//nas/share/repo", None)
    assert metadata["localhost"] == antigravity.Metadata("/srv/app", None)
    assert metadata["bad-uri"] == antigravity.Metadata("", None)
    assert metadata["bad-json"] == antigravity.Metadata("", None)
    assert metadata["empty-id"] == antigravity.Metadata("", None)
    assert "" not in metadata
    assert metadata["child-db"] == antigravity.Metadata("/Users/me/My Project", "posix")
    assert metadata["child-fs"] == antigravity.Metadata("/fs/project", "parent-fs")
    assert metadata["parent-fs"] == antigravity.Metadata("/fs/project", None)
    assert metadata["broken"] == antigravity.Metadata("", "parent-fs")


def test_read_metadata_reports_corrupt_database_while_keeping_subagent_links(
    tmp_path: Path,
) -> None:
    root = tmp_path / "antigravity"
    sub_dir = root / "brain" / "parent-1" / ".system_generated" / "subagents"
    sub_dir.mkdir(parents=True)
    (sub_dir / "child-1.json").write_text(
        json.dumps({"conversationId": "child-1", "workspaceUris": ["file:///work"]}),
        encoding="utf-8",
    )
    (root / antigravity.SUMMARIES_DB).write_bytes(b"not a database\n" * 100)

    metadata, error = antigravity.read_metadata(root)

    assert error is not None
    assert "not a database" in error
    assert metadata["child-1"] == antigravity.Metadata("/work", "parent-1")


def test_read_metadata_handles_missing_root_and_missing_sqlite3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert antigravity.read_metadata(tmp_path / "missing") == ({}, None)
    assert antigravity.transcript_paths(tmp_path / "missing") == []

    root = tmp_path / "no-sqlite"
    root.mkdir()
    (root / antigravity.SUMMARIES_DB).write_bytes(b"")
    real_import = builtins.__import__

    def block_sqlite(name: str, *args: object, **kwargs: object) -> object:
        if name == "sqlite3":
            raise ImportError("no sqlite3")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.delitem(sys.modules, "sqlite3", raising=False)
    monkeypatch.setattr(builtins, "__import__", block_sqlite)
    metadata, error = antigravity.read_metadata(root)
    assert metadata == {}
    assert error == "this Python has no sqlite3 module"


def test_transcript_paths_and_session_id_for_path(tmp_path: Path) -> None:
    root = tmp_path / "ag"
    log = root / "brain" / "conv-abc" / ".system_generated" / "logs" / "transcript_full.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("", encoding="utf-8")
    # Compact transcript alone is ignored.
    compact = root / "brain" / "conv-compact" / ".system_generated" / "logs" / "transcript.jsonl"
    compact.parent.mkdir(parents=True)
    compact.write_text("", encoding="utf-8")

    found = antigravity.transcript_paths(root)

    assert found == [("conv-abc", log)]
    assert antigravity.session_id_for_path(log) == "conv-abc"


def test_parse_handles_unicode_and_replaces_lone_surrogates_from_json_escapes() -> None:
    # Raw JSON with valid non-ASCII (emoji, CJK, accents) plus lone UTF-16 surrogates (\ud800).
    raw = (
        '{"step_index":0,"source":"USER_EXPLICIT","type":"USER_INPUT","status":"DONE",'
        '"created_at":"2026-10-25T09:00:00Z",'
        '"content":"<USER_REQUEST>\\nCaf\\u00e9 \\u65e5\\u672c\\u8a9e \\ud83d\\ude00 \\ud800\\n</USER_REQUEST>"}\n'
        '{"step_index":1,"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE",'
        '"created_at":"2026-10-25T09:01:00Z",'
        '"content":"Reply \\udfff","tool_calls":[{"name":"run_command","args":{"CommandLine":"echo \\ud800"}}]}\n'
    )
    session = antigravity.parse(raw, "unicode-conv")

    assert [m.text for m in session.messages] == ["Café 日本語 😀 \ufffd", "Reply \ufffd"]
    assert session.messages[1].commands == ("echo \ufffd",)
    # Every retained string must encode cleanly as UTF-8.
    for message in session.messages:
        message.text.encode("utf-8")
        for command in message.commands:
            command.encode("utf-8")


def test_read_metadata_handles_wal_closed_without_writing_and_wal_active_with_live_rows(
    tmp_path: Path,
) -> None:
    root = tmp_path / "antigravity"
    root.mkdir()
    db_path = root / antigravity.SUMMARIES_DB
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(
            "CREATE TABLE conversation_summaries "
            "(conversation_id text PRIMARY KEY, workspace_uris text NOT NULL, "
            "parent_conversation_id text NOT NULL DEFAULT '')"
        )
        connection.execute(
            "INSERT INTO conversation_summaries VALUES "
            "('utf8-path', '[\"file:///Users/me/caf%C3%A9\"]', ''),"
            "('bad-pct', '[\"file:///Users/me/%FF/proj\"]', ''),"
            "('newline-uri', '[\"file:///Users/me/bad%0Apath\"]', ''),"
            "('newline-host', '[\"file://bad%0Ahost/share\"]', '')"
        )
        connection.commit()

    # After clean close, no -wal/-shm files exist; read_metadata must leave none behind.
    assert sorted(p.name for p in root.iterdir()) == [antigravity.SUMMARIES_DB]
    metadata, error = antigravity.read_metadata(root)
    assert error is None
    assert sorted(p.name for p in root.iterdir()) == [antigravity.SUMMARIES_DB]
    assert metadata["utf8-path"] == antigravity.Metadata("/Users/me/café", None)
    assert metadata["bad-pct"] == antigravity.Metadata("/Users/me/\ufffd/proj", None)
    assert metadata["newline-uri"] == antigravity.Metadata("", None)
    assert metadata["newline-host"] == antigravity.Metadata("", None)

    # While Antigravity holds an open WAL connection, read_metadata must see live WAL rows.
    writer = sqlite3.connect(db_path)
    try:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute(
            "INSERT INTO conversation_summaries VALUES ('live-wal', '[\"file:///live\"]', '')"
        )
        writer.commit()
        assert Path(f"{db_path}-wal").exists()
        live_metadata, live_error = antigravity.read_metadata(root)
        assert live_error is None
        assert live_metadata["live-wal"] == antigravity.Metadata("/live", None)
    finally:
        writer.close()


def test_read_metadata_tolerates_non_utf8_subagent_file(tmp_path: Path) -> None:
    root = tmp_path / "antigravity"
    sub_dir = root / "brain" / "parent-1" / ".system_generated" / "subagents"
    sub_dir.mkdir(parents=True)
    (sub_dir / "child-bad-utf8.json").write_bytes(b"\xff\xfe\x00")

    metadata, error = antigravity.read_metadata(root)

    assert error is None
    assert metadata["child-bad-utf8"] == antigravity.Metadata("", "parent-1")


def test_a_workspace_uri_that_cannot_be_parsed_is_skipped_alone(tmp_path: Path) -> None:
    root = tmp_path / "antigravity"
    root.mkdir()
    with closing(sqlite3.connect(root / antigravity.SUMMARIES_DB)) as connection:
        connection.executescript(
            """
            CREATE TABLE conversation_summaries (
                conversation_id text PRIMARY KEY,
                workspace_uris text NOT NULL,
                parent_conversation_id text NOT NULL DEFAULT ''
            );
            INSERT INTO conversation_summaries VALUES
                ('mixed', '["file://[", "file:///ok"]', ''),
                ('only-bad', '["file://["]', ''),
                ('healthy', '["file:///healthy"]', 'mixed');
            """
        )

    metadata, error = antigravity.read_metadata(root)

    assert error is None
    assert metadata == {
        "mixed": antigravity.Metadata("/ok", None),
        "only-bad": antigravity.Metadata("", None),
        "healthy": antigravity.Metadata("/healthy", "mixed"),
    }


def test_a_rewound_conversation_keeps_the_edited_prompt_and_its_replies() -> None:
    before = (
        user_record("Original prompt.", step_index=0),
        planner_record(content="Original reply.", step_index=1),
    )
    after = (
        user_record("Edited prompt.", step_index=0),
        planner_record(content="Edited reply.", step_index=1),
        user_record("Edited prompt.", step_index=0),
        planner_record(content="Third reply.", step_index=1),
    )

    original = antigravity.parse(jsonl(*before), "conv")
    rewound = antigravity.parse(jsonl(*before, *after), "conv")

    assert [message.text for message in rewound.messages] == [
        "Original prompt.",
        "Original reply.",
        "Edited prompt.",
        "Edited reply.",
        "Third reply.",
    ]
    assert rewound.duplicate_ids == 1
    assert len({message.id for message in rewound.messages}) == 5
    # Harvest owns messages by ID, so appended records must not change earlier IDs.
    assert rewound.messages[:2] == original.messages
