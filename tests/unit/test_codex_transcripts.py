"""Tests for Codex rollout parsing, injected-context removal, and shell calls."""

import json
from datetime import UTC, datetime
from pathlib import Path

from kb.hosts import codex
from kb.transcripts import synthetic_id

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "transcripts" / "codex"
TIMESTAMP = "2026-10-25T14:00:00Z"


def item(item_type: str, payload: dict[str, object], *, timestamp: str = TIMESTAMP) -> str:
    return json.dumps(
        {
            "type": "response_item",
            "timestamp": timestamp,
            "payload": {"type": item_type, **payload},
        },
        separators=(",", ":"),
    )


def message(
    role: str,
    content: object,
    *,
    message_id: str | None = "fixture-id",
    timestamp: str = TIMESTAMP,
) -> str:
    payload: dict[str, object] = {"type": "message", "role": role, "content": content}
    if message_id is not None:
        payload["id"] = message_id
    return json.dumps(
        {"type": "response_item", "timestamp": timestamp, "payload": payload},
        separators=(",", ":"),
    )


def metadata(session: str, **fields: object) -> str:
    return json.dumps(
        {"type": "session_meta", "payload": {"id": session, **fields}},
        separators=(",", ":"),
    )


def test_main_fixture_uses_filename_matching_metadata_and_filters_user_context() -> None:
    text = (FIXTURES / "sessions/2026/10/25/rollout-codex-main.jsonl").read_text(encoding="utf-8")

    session = codex.parse(text, "rollout-codex-main.jsonl")

    assert session.app == "codex"
    assert session.id == "codex-main"
    assert session.project == "/fixture/project"
    assert session.parent_session is None
    assert session.latest_timestamp == datetime(2026, 10, 25, 14, 0, 4, tzinfo=UTC)
    assert [message.id for message in session.messages] == [
        "codex-user-1",
        "codex-assistant-1",
        "codex-exec-1",
    ]
    assert session.messages[0].text == "Summarize this Codex fixture."
    assert session.messages[1].text == "The Codex fixture has a main thread."
    assert session.messages[2].commands == ("printf 'fixture command'",)
    assert all("environment_context" not in message.text for message in session.messages)


def test_timestamped_rollout_matches_the_session_id_suffix() -> None:
    fixture_path = (
        FIXTURES
        / "sessions/2026/08/17/rollout-2026-08-17T11-46-46-01a0110c-31c3-7180-98fd-9924acb7a487.jsonl"
    )

    session = codex.parse(fixture_path.read_text(encoding="utf-8"), fixture_path.name)

    assert session.id == "01a0110c-31c3-7180-98fd-9924acb7a487"
    assert session.project == "/fixture/project"
    assert [message.id for message in session.messages] == ["timestamped-user"]


def test_segment_rollout_matches_its_thread_metadata_and_keeps_the_segment_id() -> None:
    text = metadata("thread", cwd="/fixture/project") + "\n" + message("user", "Hello.") + "\n"

    session = codex.parse(text, "rollout-2026-12-09T10-51-47-thread_segment.jsonl")

    assert session.id == "thread_segment"
    assert session.project == "/fixture/project"
    assert [message.text for message in session.messages] == ["Hello."]


def test_segment_rollout_names_the_thread_it_continues() -> None:
    session = codex.parse(metadata("thread") + "\n", "rollout-thread_segment.jsonl")
    assert session.continues == "thread"
    assert codex.parse(metadata("main") + "\n", "rollout-main.jsonl").continues is None


def test_exact_segment_metadata_wins_over_earlier_thread_metadata() -> None:
    text = (
        metadata("thread", cwd="/thread", parent_thread_id="thread-parent")
        + "\n"
        + metadata("thread_segment", cwd="/segment")
        + "\n"
        + metadata("thread", cwd="/later")
        + "\n"
    )

    session = codex.parse(text, "rollout-thread_segment.jsonl")

    assert session.id == "thread_segment"
    assert session.project == "/segment"
    assert session.parent_session is None
    assert session.continues is None


def test_segment_rollout_does_not_match_metadata_for_a_prefix_of_the_thread_id() -> None:
    text = metadata("thr", cwd="/wrong") + "\n"
    session = codex.parse(text, "rollout-thread_segment.jsonl")
    assert session.id is None
    assert session.project == ""


def test_subagent_fixture_uses_parent_thread_id() -> None:
    text = (FIXTURES / "sessions/2026/10/25/rollout-codex-agent.jsonl").read_text(encoding="utf-8")
    session = codex.parse(text, "rollout-codex-agent.jsonl")
    assert session.id == "codex-agent"
    assert session.parent_session == "codex-main"
    assert [message.id for message in session.messages] == [
        "codex-agent-user",
        "codex-agent-answer",
    ]


def test_matching_metadata_wins_over_other_and_later_metadata_ids() -> None:
    text = (
        "\n".join(
            (
                metadata("other", cwd="/wrong", parent_thread_id="wrong-parent"),
                metadata(
                    "main",
                    cwd="/right",
                    parent_thread_id="parent",
                    forked_from_id="fork-owner",
                ),
                metadata("main", cwd="/later"),
            )
        )
        + "\n"
    )

    session = codex.parse(text, "rollout-main.jsonl")

    assert session.id == "main"
    assert session.project == "/right"
    assert session.parent_session == "parent"
    assert session.forked_from == "fork-owner"


def test_metadata_with_non_string_relationships_leaves_them_unset() -> None:
    text = metadata("main", cwd=4, parent_thread_id=2, forked_from_id=3) + "\n"
    session = codex.parse(text, "rollout-main.jsonl")
    assert session.id == "main"
    assert session.project == ""
    assert session.parent_session is None
    assert session.forked_from is None


def test_missing_matching_session_metadata_produces_no_session_id() -> None:
    text = metadata("different", cwd="/wrong") + "\n"
    session = codex.parse(text, "rollout-main.jsonl")
    assert session.id is None
    assert session.project == ""
    assert session.parent_session is None


def test_non_rollout_filename_cannot_match_metadata() -> None:
    assert codex.parse(metadata("main") + "\n", "main.jsonl").id is None
    assert codex.parse(metadata("main") + "\n", "rollout-.jsonl").id is None


def test_user_injected_context_blocks_are_removed_and_other_text_is_kept() -> None:
    text = message(
        "user",
        [
            {
                "type": "input_text",
                "text": (
                    "<environment_context>Drop environment.</environment_context>\n"
                    "<codex_internal_context>Drop internal.</codex_internal_context>\n"
                    "<AGENTS.md instructions>Drop instructions.</AGENTS.md instructions>\n"
                    "Keep this request."
                ),
            },
            {"type": "input_text", "text": "Second block."},
        ],
    )

    session = codex.parse(text + "\n", "rollout-main.jsonl")

    assert session.messages[0].text == "Keep this request.\nSecond block."
    assert "Drop environment" not in session.messages[0].text
    assert "Drop internal" not in session.messages[0].text
    assert "Drop instructions" not in session.messages[0].text


def test_message_with_only_injected_context_is_skipped() -> None:
    text = message(
        "user",
        [
            {
                "type": "input_text",
                "text": "<environment_context>Only injected.</environment_context>",
            }
        ],
    )
    assert codex.parse(text + "\n", "rollout-main.jsonl").messages == ()


AGENTS_FOR = (
    "# AGENTS.md instructions for /work\n\n<INSTRUCTIONS>\n## Rules\n\nDrop.\n</INSTRUCTIONS>"
)
AGENTS_BARE = "# AGENTS.md instructions\n\n<INSTRUCTIONS>\nDrop.\n</INSTRUCTIONS>\n"


def user_blocks(*texts: str) -> str:
    content = [{"type": "input_text", "text": text} for text in texts]
    return message("user", content) + "\n"


def test_injected_agents_instructions_are_removed_in_both_forms() -> None:
    for injected in (AGENTS_FOR, AGENTS_BARE):
        session = codex.parse(user_blocks(injected, "Keep this request."), "rollout-main.jsonl")

        assert [entry.text for entry in session.messages] == ["Keep this request."]


def test_a_message_of_only_agents_instructions_is_skipped() -> None:
    assert codex.parse(user_blocks(AGENTS_FOR), "rollout-main.jsonl").messages == ()


def test_text_after_agents_instructions_in_the_same_block_is_kept() -> None:
    session = codex.parse(user_blocks(AGENTS_FOR + "\nKeep this."), "rollout-main.jsonl")

    assert session.messages[0].text == "Keep this."


def test_quoted_agents_instructions_inside_a_block_are_kept() -> None:
    quoted = "The following is the agent history:\n" + AGENTS_FOR

    session = codex.parse(user_blocks(quoted), "rollout-main.jsonl")

    assert session.messages[0].text == quoted


def test_unclosed_agents_instructions_are_kept() -> None:
    unclosed = "# AGENTS.md instructions\n\n<INSTRUCTIONS>\nNo end."

    session = codex.parse(user_blocks(unclosed), "rollout-main.jsonl")

    assert session.messages[0].text == unclosed


def test_only_a_block_emptied_by_removal_is_dropped() -> None:
    stripped = codex.parse(user_blocks("First.", AGENTS_FOR, "Last."), "rollout-main.jsonl")
    untouched = codex.parse(user_blocks("First.", "", "Last."), "rollout-main.jsonl")

    assert stripped.messages[0].text == "First.\nLast."
    assert untouched.messages[0].text == "First.\n\nLast."


def test_user_and_assistant_text_blocks_use_their_roles() -> None:
    records = (
        "\n".join(
            (
                message(
                    "user",
                    [
                        {"type": "output_text", "text": "Wrong block."},
                        {"type": "text", "text": "User."},
                    ],
                    message_id="user",
                ),
                message(
                    "assistant",
                    [
                        {"type": "input_text", "text": "Wrong block."},
                        {"type": "output_text", "text": "Assistant."},
                    ],
                    message_id="assistant",
                ),
                message("developer", "Do not keep.", message_id="developer"),
            )
        )
        + "\n"
    )

    session = codex.parse(records, "rollout-main.jsonl")

    assert [(value.role, value.text) for value in session.messages] == [
        ("user", "User."),
        ("assistant", "Assistant."),
    ]


def test_plain_string_content_and_empty_content() -> None:
    records = (
        "\n".join(
            (
                message("user", "Plain user text.", message_id="plain"),
                message("assistant", 4, message_id="empty"),
            )
        )
        + "\n"
    )
    session = codex.parse(records, "rollout-main.jsonl")
    assert [value.text for value in session.messages] == ["Plain user text."]


def test_text_blocks_ignore_invalid_and_non_text_blocks() -> None:
    content = [
        3,
        {"type": "input_text", "text": 4},
        {"type": "reasoning", "text": "Do not keep."},
        {"type": "input_text", "text": "Keep."},
    ]
    session = codex.parse(message("user", content) + "\n", "rollout-main.jsonl")
    assert session.messages[0].text == "Keep."


def test_exec_custom_tool_call_and_supported_function_call_variants() -> None:
    records = (
        "\n".join(
            (
                item("custom_tool_call", {"id": "exec-1", "name": "exec", "input": "printf one"}),
                item(
                    "function_call",
                    {
                        "id": "exec-2",
                        "name": "functions.exec_command",
                        "arguments": {"cmd": "printf two"},
                    },
                ),
                item("function_call", {"id": "exec-3", "name": "shell", "input": "printf three"}),
            )
        )
        + "\n"
    )

    session = codex.parse(records, "rollout-main.jsonl")

    assert [message.commands for message in session.messages] == [
        ("printf one",),
        ("printf two",),
        ("printf three",),
    ]


def test_commands_accept_json_arguments_and_ignore_other_tool_calls() -> None:
    records = (
        "\n".join(
            (
                item(
                    "custom_tool_call",
                    {"id": "exec-json", "name": "exec", "input": '{"command":"printf json"}'},
                ),
                item("custom_tool_call", {"name": "Read", "input": "not a shell call"}),
                item(
                    "function_call", {"name": "send_message", "arguments": {"command": "not shell"}}
                ),
                item("custom_tool_call_output", {"name": "exec", "output": "never keep output"}),
            )
        )
        + "\n"
    )
    session = codex.parse(records, "rollout-main.jsonl")
    assert [message.commands for message in session.messages] == [("printf json",)]


def test_missing_command_id_is_synthetic_and_timestamp_is_normalized() -> None:
    timestamp = "2026-10-25T07:00:00-07:00"
    raw = json.dumps(
        {
            "type": "response_item",
            "timestamp": timestamp,
            "payload": {"type": "custom_tool_call", "name": "exec", "input": "printf stable"},
        }
    )

    session = codex.parse(raw + "\n", "rollout-main.jsonl")

    assert session.messages[0].id.startswith("cmd-")
    assert session.messages[0].legacy_id == synthetic_id("codex", timestamp, "assistant", "")
    assert session.messages[0].timestamp == datetime(2026, 10, 25, 14, tzinfo=UTC)


def test_invalid_tool_arguments_are_ignored() -> None:
    records = (
        "\n".join(
            (
                item("custom_tool_call", {"name": "exec", "input": None}),
                item("custom_tool_call", {"name": 4, "input": "not a call"}),
                item("function_call", {"name": "exec", "arguments": '{"other": 4}'}),
            )
        )
        + "\n"
    )
    assert codex.parse(records, "rollout-main.jsonl").messages == ()


def test_json_primitive_tool_input_is_treated_as_raw_command_text() -> None:
    record = item("custom_tool_call", {"name": "exec", "input": "123"})
    session = codex.parse(record + "\n", "rollout-main.jsonl")
    assert session.messages[0].commands == ("123",)


def test_interior_malformed_json_and_bad_response_items_are_counted() -> None:
    text = (
        "\n".join(
            (
                "not-json",
                json.dumps({"type": "response_item", "payload": 4}),
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"type": "message", "role": "user", "content": "x"},
                    }
                ),
                "[]",
                json.dumps({"type": "event_msg", "payload": {"type": "user_message"}}),
            )
        )
        + "\n"
    )
    session = codex.parse(text, "rollout-main.jsonl")
    assert session.malformed_lines == 4
    assert session.messages == ()


def test_final_bad_json_and_partial_line_make_snapshot_incomplete() -> None:
    final_bad = codex.parse(
        f"{message('user', 'Keep.', message_id='keep')}\nnot-json\n", "rollout-main.jsonl"
    )
    assert not final_bad.snapshot_complete
    assert final_bad.malformed_lines == 0
    assert len(final_bad.messages) == 1

    partial = codex.parse(
        f'{message("user", "Keep.", message_id="keep")}\n{{"type":', "rollout-main.jsonl"
    )
    assert not partial.snapshot_complete
    assert len(partial.messages) == 1


def test_duplicate_message_ids_keep_first_occurrence() -> None:
    text = (
        "\n".join(
            (
                message("user", "First.", message_id="same"),
                message("assistant", "Later.", message_id="same"),
            )
        )
        + "\n"
    )
    session = codex.parse(text, "rollout-main.jsonl")
    assert [value.text for value in session.messages] == ["First."]
    assert session.duplicate_ids == 1


def test_distinct_tool_call_ids_at_one_timestamp_keep_both_commands() -> None:
    records = [
        item(
            "function_call",
            {"call_id": call_id, "name": "functions.exec_command", "arguments": {"cmd": command}},
        )
        for call_id, command in (("call-first", "echo first"), ("call-second", "echo second"))
    ]
    text = "\n".join(records) + "\n"

    parsed = codex.parse(text, "rollout-main.jsonl")

    assert [value.commands for value in parsed.messages] == [("echo first",), ("echo second",)]
    assert [value.id for value in parsed.messages] == ["call-first", "call-second"]
    assert codex.parse(text, "rollout-main.jsonl").messages == parsed.messages


def test_repeated_command_calls_without_payload_ids_remain_distinct_and_stable() -> None:
    for call_ids in (("first", "second"), (None, None)):
        records = [
            item(
                "function_call",
                {
                    "name": "functions.exec_command",
                    "arguments": {"cmd": "echo repeated"},
                    **({"call_id": call_id} if call_id else {}),
                },
            )
            for call_id in call_ids
        ]
        text = "\n".join(records) + "\n"
        parsed = codex.parse(text, "rollout-main.jsonl")

        assert len(parsed.messages) == 2
        assert len({value.id for value in parsed.messages}) == 2
        assert [value.commands for value in parsed.messages] == [("echo repeated",)] * 2
        assert codex.parse(text, "rollout-main.jsonl").messages == parsed.messages
        appended = codex.parse(text + records[-1] + "\n", "rollout-main.jsonl")
        assert appended.messages[:2] == parsed.messages


SKILL = "<skill>\n<name>curate</name>\n<path>/skills/curate/SKILL.md</path>\nBody.\n</skill>"


def test_invoked_skills_are_recorded_from_skill_blocks() -> None:
    lines = (
        user_blocks("$curate").rstrip("\n"),
        user_blocks(SKILL).rstrip("\n"),
        user_blocks(SKILL.replace("curate", "stub-book")).rstrip("\n"),
        user_blocks(SKILL).rstrip("\n"),
    )

    session = codex.parse("\n".join(lines) + "\n", "rollout-main.jsonl")

    assert session.invoked == ("curate", "stub-book")


def test_quoted_and_assistant_skill_text_is_not_an_invocation() -> None:
    lines = (
        user_blocks("History:\n" + SKILL).rstrip("\n"),
        message("assistant", [{"type": "output_text", "text": SKILL}]),
        item("reasoning", {"summary": []}),
    )

    session = codex.parse("\n".join(lines) + "\n", "rollout-main.jsonl")

    assert session.invoked == ()


def test_skill_bodies_are_removed_and_the_invocation_is_kept() -> None:
    lines = (user_blocks("$curate").rstrip("\n"), user_blocks(SKILL).rstrip("\n"))

    session = codex.parse("\n".join(lines) + "\n", "rollout-main.jsonl")

    assert [entry.text for entry in session.messages] == ["$curate"]
    assert session.invoked == ("curate",)


def test_a_skill_block_with_text_after_it_is_kept_whole() -> None:
    trailing = SKILL + "\nAnd then this."

    session = codex.parse(user_blocks(trailing), "rollout-main.jsonl")

    assert session.messages[0].text == trailing
    assert session.invoked == ("curate",)


def test_programs_read_shell_commands_and_exec_scripts() -> None:
    assert codex.programs("git status") == ("git",)
    assert codex.programs('await tools.exec_command({cmd:"uv run pytest; rg x"})') == ("uv", "rg")
    assert codex.programs('await tools.apply_patch("*** Begin Patch")') == ("patch",)
    assert codex.programs("await tools.exec_command({cmd: `ls ${dir}`})") == ("js",)
