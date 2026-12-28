"""Unit tests for extracting kb calls and outputs from Antigravity transcripts."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kb.hosts import antigravity


def jsonl(*records: object) -> str:
    return "".join(json.dumps(record) + "\n" for record in records)


def planner(
    step_index: int | None,
    tool_calls: list[dict[str, object]],
    created_at: str = "2026-11-03T10:00:00Z",
    *,
    status: str = "DONE",
) -> dict[str, object]:
    record: dict[str, object] = {
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": status,
        "created_at": created_at,
        "tool_calls": tool_calls,
    }
    if step_index is not None:
        record["step_index"] = step_index
    return record


def generic(
    step_index: int,
    content: object,
    created_at: str = "2026-11-03T10:00:01Z",
    *,
    status: str = "DONE",
    error: str | None = None,
) -> dict[str, object]:
    record: dict[str, object] = {
        "step_index": step_index,
        "source": "MODEL",
        "type": "GENERIC",
        "status": status,
        "created_at": created_at,
        "content": content,
    }
    if error is not None:
        record["error"] = error
    return record


def run_cmd(command: str) -> dict[str, object]:
    return {"name": "run_command", "args": {"CommandLine": command, "WaitMsBeforeAsync": 5000}}


def test_kb_calls_pairs_run_command_by_step_offset_and_normalizes_crlf() -> None:
    text = jsonl(
        planner(
            1,
            [
                {"name": "read_file", "args": {"Path": "/work/a.md"}},
                run_cmd("kb recall nas backup"),
                run_cmd("git status"),
                run_cmd("kb read knowledge/nas.md#backup"),
            ],
        ),
        generic(2, "Created At: t\nCompleted At: t\nfile body"),
        generic(
            3,
            "Created At: 2026-11-03T02:00:01-08:00\n"
            "Completed At: 2026-11-03T02:00:02-08:00\n"
            "Command exited with code 0.\n\n"
            "Command output:\nknowledge/nas.md#backup | 2026-11-01\r\nBackup runs hourly.\r\n",
        ),
        generic(4, "Created At: t\nCompleted At: t\nCommand exited with code 0.\n"),
        generic(
            5, "Created At: t\nCompleted At: t\nCommand exited with code 0.\n\nCommand output:"
        ),
    )

    calls = antigravity.kb_calls(text, "conv-1", "/work")

    assert len(calls) == 2
    recall, read = calls
    assert recall.app == "antigravity"
    assert recall.session_id == "conv-1"
    assert recall.project == "/work"
    assert recall.subcommand == "recall"
    assert recall.arguments == ("nas", "backup")
    assert recall.output == "knowledge/nas.md#backup | 2026-11-01\nBackup runs hourly.\n"
    assert recall.excluded is None
    assert read.subcommand == "read"
    assert read.output == ""
    assert read.excluded is None


def test_kb_calls_handles_empty_exit_code_output_and_skips_canceled_planner() -> None:
    text = jsonl(
        planner(1, [run_cmd("kb recall stale")], status="CANCELED"),
        planner(1, [run_cmd("kb recall fresh")], status="DONE"),
        generic(2, "Created At: t\nCompleted At: t\nCommand exited with code 0."),
    )

    calls = antigravity.kb_calls(text, "conv-retry")

    assert len(calls) == 1
    assert calls[0].arguments == ("fresh",)
    assert calls[0].output == ""
    assert calls[0].excluded is None


def test_kb_calls_marks_missing_shared_incomplete_and_unsupported_exclusions() -> None:
    text = jsonl(
        planner(
            1,
            [
                run_cmd("kb recall a && kb recall b"),
                run_cmd("kb recall truncated"),
                run_cmd("kb recall background"),
                run_cmd("kb recall running"),
                run_cmd("kb recall errored"),
                run_cmd("kb recall weird"),
                run_cmd("kb recall non-str"),
                run_cmd("kb recall missing"),
            ],
        ),
        generic(2, "Created At: t\nCommand exited with code 0.\n\nCommand output:\nboth\n"),
        generic(
            3,
            "Created At: t\nCompleted At: t\n"
            "The tool's output was truncated due to being too long.\n",
        ),
        generic(
            4,
            "Created At: t\nTool is running as a background task with task id: conv/task-4\n",
        ),
        generic(5, "Created At: t\nStill going", status="RUNNING"),
        generic(6, "Created At: t\nCommand exited with code 1.", status="ERROR", error="boom"),
        generic(7, "Created At: t\nUnexpected payload format"),
        generic(8, 12345),
        # Step 9 is missing.
        planner(None, [run_cmd("kb recall unindexed")]),
    )

    calls = antigravity.kb_calls(text, "conv-ex")

    assert [(c.arguments, c.excluded, c.output) for c in calls] == [
        (("a",), "shared", None),
        (("b",), "shared", None),
        (("truncated",), "incomplete", None),
        (("background",), "incomplete", None),
        (("running",), "incomplete", None),
        (("errored",), "unsupported", None),
        (("weird",), "unsupported", None),
        (("non-str",), "unsupported", None),
        (("missing",), "missing", None),
        (("unindexed",), "missing", None),
    ]


def test_kb_calls_rejects_exit_line_with_unexpected_trailing_section() -> None:
    text = jsonl(
        planner(1, [run_cmd("kb recall bad-tail")]),
        generic(2, "Created At: t\nCommand exited with code 0.\nSomething unexpected"),
    )

    calls = antigravity.kb_calls(text, "conv-tail")

    assert len(calls) == 1
    assert calls[0].excluded == "unsupported"


def test_read_store_scans_brain_transcripts_and_attaches_project_metadata(tmp_path: Path) -> None:
    root = tmp_path / "antigravity"
    good = root / "brain" / "conv-1" / ".system_generated" / "logs" / "transcript_full.jsonl"
    good.parent.mkdir(parents=True)
    good.write_text(
        jsonl(
            planner(0, [run_cmd("kb recall topic")], created_at="2026-11-03T10:00:00Z"),
            generic(
                1,
                "Created At: t\nCommand exited with code 0.\n\nCommand output:\nresult\n",
                created_at="2026-11-03T10:00:05Z",
            ),
        ),
        encoding="utf-8",
    )
    bad = root / "brain" / "conv-2" / ".system_generated" / "logs" / "transcript_full.jsonl"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"\xff\xfe")
    with closing(sqlite3.connect(root / antigravity.SUMMARIES_DB)) as connection:
        connection.execute(
            "CREATE TABLE conversation_summaries "
            "(conversation_id text PRIMARY KEY, workspace_uris text NOT NULL, "
            "parent_conversation_id text NOT NULL DEFAULT '')"
        )
        connection.execute(
            "INSERT INTO conversation_summaries VALUES ('conv-1', '[\"file:///proj\"]', '')"
        )
        connection.commit()

    other = tmp_path / "antigravity-cli"
    in_cli = other / "brain" / "conv-3" / good.relative_to(root / "brain" / "conv-1")
    in_cli.parent.mkdir(parents=True)
    in_cli.write_bytes(good.read_bytes())

    store = antigravity.read_store((root, other))

    assert store.files == 3
    assert store.unreadable == 1
    assert store.first == datetime(2026, 11, 3, 10, 0, 0, tzinfo=UTC)
    assert store.last == datetime(2026, 11, 3, 10, 0, 5, tzinfo=UTC)
    # The second root has no summaries database, so its call has no project.
    assert [(call.project, call.output) for call in store.calls] == [
        ("/proj", "result\n"),
        ("", "result\n"),
    ]


@pytest.mark.parametrize("name", [["run_command"], {"tool": "run_command"}])
def test_a_tool_name_that_is_not_a_string_is_skipped_alone(name: object) -> None:
    malformed: dict[str, object] = {"name": name, "args": {"CommandLine": "kb recall malformed"}}
    text = jsonl(
        planner(1, [malformed, run_cmd("kb recall alpha")]),
        generic(2, "Created At: t\nCommand exited with code 0.\n\nCommand output:\nignored"),
        generic(3, "Created At: t\nCommand exited with code 0.\n\nCommand output:\nalpha output"),
        planner(4, [run_cmd("kb recall beta")]),
        generic(5, "Created At: t\nCommand exited with code 0.\n\nCommand output:\nbeta output"),
    )

    session = antigravity.parse(text, "conv")
    calls = antigravity.kb_calls(text, "conv")

    assert [message.commands for message in session.messages] == [
        ("kb recall alpha",),
        ("kb recall beta",),
    ]
    assert session.malformed_lines == 0
    assert [(call.arguments, call.output) for call in calls] == [
        (("alpha",), "alpha output"),
        (("beta",), "beta output"),
    ]


def test_an_abandoned_call_does_not_take_the_output_of_a_rewound_step() -> None:
    text = jsonl(
        planner(1, [run_cmd("kb recall abandoned")]),
        planner(1, [run_cmd("git status")], created_at="2026-11-03T10:01:00Z"),
        generic(2, "Created At: t\nCommand exited with code 0.\n\nCommand output:\nclean\n"),
    )

    calls = antigravity.kb_calls(text, "conv")

    assert [(call.arguments, call.excluded) for call in calls] == [(("abandoned",), "missing")]


@pytest.mark.parametrize(
    ("tail", "output"),
    [("\nCommand output:\nno match\n", "no match\n"), ("\nCommand output:", ""), ("", "")],
)
def test_a_sandbox_notice_before_the_output_is_not_part_of_it(tail: str, output: str) -> None:
    notice = "There were sandbox errors that may or may not be related to the failure."
    text = jsonl(
        planner(1, [run_cmd("kb read knowledge/missing.md")]),
        generic(2, f"Created At: t\nCommand exited with code 1.\n\n{notice}\n{tail}"),
    )

    calls = antigravity.kb_calls(text, "conv")

    assert [(call.output, call.excluded) for call in calls] == [(output, None)]
