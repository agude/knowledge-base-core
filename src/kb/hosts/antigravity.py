"""Parse Google Antigravity JSONL transcripts into the neutral transcript model.

Antigravity writes each conversation under `<app_data_dir>/brain/<conversation-id>/`:
the untruncated JSONL log lives at `.system_generated/logs/transcript_full.jsonl`, and
per-conversation workspace URIs and parent links live in `<app_data_dir>/conversation_summaries.db`
(with subagent parent links also recorded under `.system_generated/subagents/*.json`).
"""

import hashlib
import json
import re
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from kb.shellcalls import Invocation, invocations, sole_invocation
from kb.transcripts import (
    App,
    KbCall,
    Message,
    Role,
    Scan,
    Session,
    Store,
    add_invoked,
    complete_lines,
    earlier,
    later,
    parse_timestamp,
    synthetic_command_id,
    synthetic_id,
    unique_messages,
)
from kb.transcripts import read_store as read_transcript_store

APP: App = "antigravity"
SUMMARIES_DB = "conversation_summaries.db"
SUMMARIES_QUERY = (
    "SELECT conversation_id, workspace_uris, parent_conversation_id FROM conversation_summaries"
)
TRANSCRIPT_GLOB = "*/.system_generated/logs/transcript_full.jsonl"
SUBAGENTS_GLOB = "*/.system_generated/subagents/*.json"
SHELL_TOOLS = frozenset({"run_command"})

# Antigravity wraps user prompts in <USER_REQUEST> and appends metadata blocks after it.
# Matching greedily inside <USER_REQUEST> up to the closing tag before outer metadata blocks
# preserves literal </USER_REQUEST> or metadata tags quoted inside the user's own text.
USER_REQUEST_ENVELOPE = re.compile(
    r"\A\s*<USER_REQUEST>(.*)</USER_REQUEST>"
    r"(?:\s*<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|EPHEMERAL_MESSAGE)\b[^>]*>.*?"
    r"</\2\s*>)*\s*\Z",
    re.DOTALL,
)
INJECTED_BLOCKS = (
    re.compile(
        r"<ADDITIONAL_METADATA\b[^>]*>.*?</ADDITIONAL_METADATA\s*>", re.IGNORECASE | re.DOTALL
    ),
    re.compile(
        r"<USER_SETTINGS_CHANGE\b[^>]*>.*?</USER_SETTINGS_CHANGE\s*>", re.IGNORECASE | re.DOTALL
    ),
    re.compile(r"<EPHEMERAL_MESSAGE\b[^>]*>.*?</EPHEMERAL_MESSAGE\s*>", re.IGNORECASE | re.DOTALL),
)
# A slash command or skill invoked at the start of a user prompt, e.g. `/curate`.
# Requiring whitespace or end-of-string after the name avoids matching POSIX paths like `/usr/bin`.
SLASH_COMMAND = re.compile(r"\A\s*/([A-Za-z0-9][A-Za-z0-9_-]*)(?=\s|\Z)")
EXIT_CODE_LINE = re.compile(r"^Command exited with code -?\d+\.$")
LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")
TRUNCATED_PREFIX = "The tool's output was truncated"
BACKGROUND_PREFIX = "Tool is running as a background task"
COMMAND_OUTPUT_MARKER = "\nCommand output:"
# A failed command's result can hold this one-line notice before its output.
SANDBOX_NOTICE = "\nThere were sandbox errors "
# A retained message's role, text, and commands.
StepContent = tuple[Role, str, tuple[str, ...]]


@dataclass(frozen=True)
class Metadata:
    """Per-conversation metadata read from Antigravity's summaries database and subagent files."""

    project: str = ""
    parent_session: str | None = None


NO_METADATA = Metadata()


def session_id_for_path(path: Path) -> str:
    """The conversation ID for a transcript at `brain/<id>/.system_generated/logs/FILE`."""
    return path.parents[2].name


def transcript_paths(root: Path) -> list[tuple[str, Path]]:
    """Every Antigravity `transcript_full.jsonl` under `<root>/brain`, with its conversation ID."""
    brain = root / "brain"
    if not brain.is_dir():
        return []
    return [(session_id_for_path(path), path) for path in sorted(brain.glob(TRANSCRIPT_GLOB))]


def read_metadata(root: Path) -> tuple[dict[str, Metadata], str | None]:
    """Read workspace paths and parent links from `conversation_summaries.db` and subagent files.

    A missing database is not an error. When the database exists but cannot be read, its error
    text is returned alongside any metadata recovered from `.system_generated/subagents/*.json`.
    """
    metadata, db_error = _read_summaries_db(root / SUMMARIES_DB)
    _merge_subagent_files(root / "brain", metadata)
    return metadata, db_error


def _read_summaries_db(database: Path) -> tuple[dict[str, Metadata], str | None]:
    """Read `conversation_summaries.db` read-only in one transaction."""
    try:
        exists = database.is_file()
    except OSError as error:
        return {}, error.strerror or type(error).__name__
    if not exists:
        return {}, None
    try:
        # Imported here, so a Python built without sqlite3 still runs kb for the other hosts.
        import sqlite3
    except ImportError:
        return {}, "this Python has no sqlite3 module"
    metadata: dict[str, Metadata] = {}
    try:
        # When Antigravity is closed there is no -wal sidecar; immutable=1 prevents SQLite from
        # creating -wal/-shm files during read-only scans and lets read-only directories work.
        # When -wal exists (Antigravity is running), mode=ro reads live WAL frames too.
        has_wal = Path(f"{database}-wal").exists()
        query = "mode=ro" if has_wal else "mode=ro&immutable=1"
        uri = f"{database.resolve().as_uri()}?{query}"
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as connection:
            connection.execute("BEGIN")
            for row in connection.execute(SUMMARIES_QUERY):
                conversation_id, workspace_uris, parent_id = row
                if not isinstance(conversation_id, str) or not conversation_id:
                    continue
                project = _first_workspace_path(workspace_uris)
                parent = parent_id if isinstance(parent_id, str) and parent_id else None
                metadata[conversation_id] = Metadata(project=project, parent_session=parent)
    except sqlite3.Error as error:
        return {}, str(error)
    except OSError as error:
        return {}, error.strerror or type(error).__name__
    return metadata, None


def _merge_subagent_files(brain: Path, metadata: dict[str, Metadata]) -> None:
    """Fill missing parent links and workspace paths from `.system_generated/subagents/*.json`."""
    if not brain.is_dir():
        return
    for path in sorted(brain.glob(SUBAGENTS_GLOB)):
        parent_id = path.parents[2].name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            data = None
        child_id = path.stem
        project = ""
        if isinstance(data, Mapping):
            raw_id = data.get("conversationId")
            if isinstance(raw_id, str) and raw_id:
                child_id = raw_id
            project = _first_workspace_path(data.get("workspaceUris"))
        existing = metadata.get(child_id, NO_METADATA)
        metadata[child_id] = Metadata(
            project=existing.project or project,
            parent_session=existing.parent_session or parent_id,
        )
        if project:
            parent_meta = metadata.get(parent_id, NO_METADATA)
            if not parent_meta.project:
                metadata[parent_id] = Metadata(
                    project=project, parent_session=parent_meta.parent_session
                )


def _first_workspace_path(value: object) -> str:
    """The first local `file://` path from a workspace URI list or its JSON encoding."""
    uris: object = value
    if isinstance(value, str):
        if not value:
            return ""
        try:
            uris = json.loads(value)
        except json.JSONDecodeError:
            return ""
    if not isinstance(uris, list):
        return ""
    for item in uris:
        if isinstance(item, str):
            local = _uri_to_path(item)
            if local:
                return local
    return ""


def _uri_to_path(uri: str) -> str:
    """Convert a `file://` URI to a POSIX-style path, handling Windows drive letters and UNC.

    A URI that cannot be parsed has no path.
    """
    try:
        parsed = urlparse(uri)
    except ValueError:
        return ""
    if parsed.scheme.lower() != "file":
        return ""
    path = unquote(parsed.path)
    if not path or any(char in path for char in ("\r", "\n", "\0")):
        return ""
    netloc = unquote(parsed.netloc)
    if netloc and netloc.lower() != "localhost":
        if any(char in netloc for char in ("\r", "\n", "\0")):
            return ""
        return f"//{netloc}{path}"
    if len(path) >= 3 and path[0] == "/" and path[1].isalpha() and path[2] == ":":
        return path[1:]
    return path


def parse(
    text: str,
    session_id: str,
    parent_session: str | None = None,
    project: str = "",
) -> Session:
    """Parse one Antigravity `transcript_full.jsonl` snapshot without reading the filesystem."""
    lines, complete = complete_lines(text)
    messages: list[Message] = []
    step_contents: dict[str, StepContent] = {}
    latest_timestamp: datetime | None = None
    malformed = 0
    invoked: list[str] = []

    for index, line in enumerate(lines):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            if index == len(lines) - 1:
                complete = False
            else:
                malformed += 1
            continue
        if not isinstance(record, dict):
            malformed += 1
            continue
        record_timestamp = parse_timestamp(record.get("created_at"))
        latest_timestamp = later(latest_timestamp, record_timestamp)
        message, invalid = _message(record, session_id)
        if invalid:
            malformed += 1
        if message is not None:
            messages.append(_with_branch_id(message, step_contents))
            if message.role == "user":
                add_invoked(invoked, _invoked_names(message.text))

    unique, duplicates = unique_messages(messages)
    return Session(
        app=APP,
        id=session_id,
        project=project,
        parent_session=parent_session,
        forked_from=None,
        messages=unique,
        latest_timestamp=latest_timestamp,
        snapshot_complete=complete,
        malformed_lines=malformed,
        duplicate_ids=duplicates,
        invoked=tuple(invoked),
    )


def _with_branch_id(message: Message, step_contents: dict[str, StepContent]) -> Message:
    """The message, with its own ID when its step index already held different content.

    Antigravity appends to the log and reuses step indices when the user rewinds a conversation.
    A retry that repeats the content keeps the ID, so it is dropped as a duplicate. An edited
    prompt and the replies to it are new messages. step_contents holds each ID's first content.
    """
    content = (message.role, message.text, message.commands)
    if step_contents.setdefault(message.id, content) == content:
        return message
    material = json.dumps(content, ensure_ascii=True).encode("utf-8")
    return replace(message, id=f"{message.id}-{hashlib.sha256(material).hexdigest()[:16]}")


def _message(record: Mapping[str, object], session_id: str) -> tuple[Message | None, bool]:
    """Return the retained user or assistant message and whether its record was malformed."""
    step_type = record.get("type")
    status = record.get("status")
    if status == "CANCELED":
        return None, False
    if step_type == "USER_INPUT":
        if record.get("source") != "USER_EXPLICIT":
            return None, False
        raw_content = record.get("content")
        if not isinstance(raw_content, str):
            return None, True
        text = _sanitize(_user_text(raw_content))
        if not text.strip():
            return None, False
        return _make_message(record, session_id, "user", text, ())
    if step_type == "PLANNER_RESPONSE":
        raw_content = record.get("content")
        text = _sanitize(raw_content) if isinstance(raw_content, str) else ""
        commands = _shell_commands(record.get("tool_calls"))
        if not text.strip() and not commands:
            return None, False
        return _make_message(record, session_id, "assistant", text, tuple(commands))
    return None, False


def _make_message(
    record: Mapping[str, object],
    session_id: str,
    role: Role,
    text: str,
    commands: tuple[str, ...],
) -> tuple[Message | None, bool]:
    """Validate a step's timestamp and assign its session-scoped step ID or synthetic ID."""
    timestamp_value = record.get("created_at")
    timestamp = parse_timestamp(timestamp_value)
    if timestamp is None:
        return None, True
    step_index = record.get("step_index")
    legacy_id: str | None = None
    generated = False
    if isinstance(step_index, int) and not isinstance(step_index, bool) and step_index >= 0:
        # step_index restarts at 0 in every conversation, so prefix it with session_id so
        # harvest ownership keys (app, message.id) never collide across conversations.
        message_id = f"{session_id}-step-{step_index}"
    else:
        original_timestamp = timestamp_value if isinstance(timestamp_value, str) else ""
        message_id = synthetic_id(APP, original_timestamp, role, text)
        if commands:
            legacy_id = message_id
            message_id = synthetic_command_id(APP, original_timestamp, role, text, commands)
            generated = True
    return Message(message_id, timestamp, role, text, commands, legacy_id, generated), False


def _user_text(content: str) -> str:
    """Extract the user's message text, stripping Antigravity's request and metadata envelopes."""
    match = USER_REQUEST_ENVELOPE.match(content)
    if match is not None:
        inner = match.group(1)
        if inner.startswith("\r\n"):
            inner = inner[2:]
        elif inner.startswith("\n"):
            inner = inner[1:]
        if inner.endswith("\r\n"):
            inner = inner[:-2]
        elif inner.endswith("\n"):
            inner = inner[:-1]
        return inner
    text = content
    for block in INJECTED_BLOCKS:
        text = block.sub("", text)
    return text.strip("\r\n")


def _invoked_names(text: str) -> list[str]:
    """The slash command or skill name opening a user message, if any."""
    match = SLASH_COMMAND.match(text)
    return [match.group(1)] if match is not None else []


def _shell_commands(tool_calls: object) -> list[str]:
    """Extract shell commands from `run_command` entries in a planner response's `tool_calls`."""
    if not isinstance(tool_calls, list):
        return []
    commands: list[str] = []
    for call in tool_calls:
        command = _shell_command(call)
        if command is not None:
            commands.append(command)
    return commands


def _sanitize(text: str) -> str:
    """Replace lone UTF-16 surrogates from JSON escapes so downstream UTF-8 encoding never fails."""
    return LONE_SURROGATE.sub("\ufffd", text)


def _shell_command(call: object) -> str | None:
    """The `CommandLine` string of one `run_command` tool call, or None."""
    if not isinstance(call, Mapping):
        return None
    name = call.get("name")
    if not isinstance(name, str) or name not in SHELL_TOOLS:
        return None
    arguments = call.get("args")
    if not isinstance(arguments, Mapping):
        return None
    command = arguments.get("CommandLine")
    return _sanitize(command) if isinstance(command, str) else None


@dataclass
class _ToolCall:
    """One `run_command` call that ran at least one recorded kb call, and its paired result.

    excluded is "missing" until the matching GENERIC step pairs with the call. After that it is
    None for a usable output, and otherwise the reason the output is not usable.
    """

    timestamp: datetime | None
    command: str
    found: tuple[Invocation, ...]
    output: str | None = None
    excluded: str | None = "missing"


def kb_calls(text: str, session_id: str | None, project: str = "") -> tuple[KbCall, ...]:
    """The recorded kb calls in one Antigravity transcript, each with its paired output."""
    return _scan(text, session_id, project).calls


def read_store(root: Path) -> Store:
    """Read every Antigravity transcript under `<root>/brain`. Only the files are read.

    An unreadable file is counted and skipped.
    """
    metadata, _error = read_metadata(root)
    paths = [path for _, path in transcript_paths(root)]

    def scan(text: str, path: Path) -> Scan:
        session_id = session_id_for_path(path)
        project = metadata.get(session_id, NO_METADATA).project
        return _scan(text, session_id, project)

    return read_transcript_store(paths, scan)


def _scan(text: str, session_id: str | None, project: str = "") -> Scan:
    """Pair each `run_command` kb call in a planner step with its following `GENERIC` result step.

    A `PLANNER_RESPONSE` at `step_index = S` with `N` tool calls emits its results as `GENERIC`
    steps at `step_index = S + 1 + k` for `0 <= k < N`.
    """
    lines, _complete = complete_lines(text)
    first: datetime | None = None
    last: datetime | None = None
    pending: dict[int, _ToolCall] = {}
    tool_calls: list[_ToolCall] = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        moment = parse_timestamp(record.get("created_at"))
        first = earlier(first, moment)
        last = later(last, moment)
        step_type = record.get("type")
        raw_index = record.get("step_index")
        step_number = (
            raw_index
            if isinstance(raw_index, int) and not isinstance(raw_index, bool) and raw_index >= 0
            else None
        )
        if step_type in ("USER_INPUT", "PLANNER_RESPONSE") and step_number is not None:
            # A rewind reuses step indices, so an abandoned call must not take a later result.
            pending = {index: call for index, call in pending.items() if index < step_number}
        if step_type == "PLANNER_RESPONSE" and record.get("status") != "CANCELED":
            raw_calls = record.get("tool_calls")
            if not isinstance(raw_calls, list):
                continue
            for offset, raw_call in enumerate(raw_calls):
                command = _shell_command(raw_call)
                found = invocations(command) if command is not None else ()
                if command is not None and found:
                    call = _ToolCall(moment, command, found)
                    tool_calls.append(call)
                    if step_number is not None:
                        pending[step_number + 1 + offset] = call
        elif step_type == "GENERIC" and step_number is not None and step_number in pending:
            call = pending.pop(step_number)
            call.output, call.excluded = _output(record)
    calls = tuple(
        _kb_call(call, found, session_id, project) for call in tool_calls for found in call.found
    )
    return Scan(calls, first, last)


def _output(record: Mapping[str, object]) -> tuple[str | None, str | None]:
    """A `GENERIC` step's command output, or None and the reason it is not usable."""
    status = record.get("status")
    if status == "RUNNING":
        return None, "incomplete"
    if status != "DONE" or record.get("error"):
        return None, "unsupported"
    content = record.get("content")
    if not isinstance(content, str):
        return None, "unsupported"
    body = _strip_timestamps(content.replace("\r\n", "\n"))
    if body.startswith((TRUNCATED_PREFIX, BACKGROUND_PREFIX)):
        return None, "incomplete"
    first_line, separator, rest = body.partition("\n")
    if not EXIT_CODE_LINE.fullmatch(first_line):
        return None, "unsupported"
    if rest.startswith(SANDBOX_NOTICE):
        rest = rest[1:].partition("\n")[2]
    if not separator or not rest:
        return "", None
    if rest == COMMAND_OUTPUT_MARKER:
        return "", None
    marker_line = COMMAND_OUTPUT_MARKER + "\n"
    if rest.startswith(marker_line):
        return _sanitize(rest.removeprefix(marker_line)), None
    return None, "unsupported"


def _strip_timestamps(text: str) -> str:
    """Drop leading `Created At:` and `Completed At:` header lines from a `GENERIC` step."""
    lines = text.split("\n")
    start = 0
    while start < len(lines) and lines[start].startswith(("Created At: ", "Completed At: ")):
        start += 1
    return "\n".join(lines[start:])


def _kb_call(call: _ToolCall, found: Invocation, session_id: str | None, project: str) -> KbCall:
    """One kb call. Its output is its own only when its tool call ran no other kb call."""
    excluded = "shared" if sole_invocation(call.command) is None else call.excluded
    return KbCall(
        app=APP,
        session_id=session_id,
        timestamp=call.timestamp,
        project=project,
        command=call.command,
        subcommand=found.subcommand,
        arguments=found.arguments,
        output=None if excluded is not None else call.output,
        excluded=excluded,
    )
