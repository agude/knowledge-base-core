"""The host text that the dotfiles install, and the edits that setup makes to its targets.

These are pure functions. `kb setup --print` writes the text to stdout, doctor compares the
installed copies with it, and setup applies the edits to the config file and the hook. Skill
package data and installation are handled by kb.skills.
"""

import json
import re
import tomllib
from dataclasses import dataclass
from enum import Enum
from importlib import resources
from pathlib import Path
from typing import Any, Literal

from kb import corpus, toml_edit
from kb.errors import KbError
from kb.platform import WINDOWS

BEGIN_MARKER = "<!-- kb:begin -->"
END_MARKER = "<!-- kb:end -->"
POLICY_PLACEHOLDER = "{content_policy}"
POLICY_CLAUSE = " Content policy: " + POLICY_PLACEHOLDER
MAX_BLOCK_LINES = 12
WORKING_COMMANDS = (
    "recall",
    "read",
    "map",
    "questions",
    "evidence",
    "observe",
    "gap",
    "facts list",
    "facts search",
    "facts read",
    "facts settle",
)
ITEMS = (
    "instructions",
    "allow-claude",
    "allow-codex",
    "antigravity-rule",
    "allow-antigravity",
)
CODEX_RULES_HEADER = (
    "# kb working-agent commands. Install as a regular file under $CODEX_HOME/rules/;"
    " Codex skips symbolic links."
)
HOOK_MARKER = "# Installed by kb setup. Do not edit; run kb setup again to update."
UNQUOTABLE = ("'", "\r", "\n", "\0")
VERSION_OUTPUT = re.compile(r"kb [0-9][0-9A-Za-z.+-]*\n?")
CONTENT_LINE = re.compile(r'[ \t]*content[ \t]*=[ \t]*"(?:[^"\\\r\n]|\\.)*"[ \t]*(?:#[^\r\n]*)?')


class HookAction(Enum):
    """What setup does with the hook path, by the table in section 5.2 of the plan."""

    INSTALL = "install"
    UNCHANGED = "unchanged"
    UPDATE = "update"
    REFUSE_FOREIGN = "refuse-foreign"


@dataclass(frozen=True)
class ExistingHook:
    """What occupies the hook path: nothing, a symbolic link, a regular file, or another kind."""

    kind: Literal["absent", "link", "file", "other"]
    link_target: str = ""
    data: bytes = b""


def read_agent_text(path: Path) -> str:
    """Read host text without changing its line endings or UTF-8 marker."""
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        encoding = (
            "UTF-16" if error.object.startswith((b"\xff\xfe", b"\xfe\xff")) else "invalid UTF-8"
        )
        raise KbError(f"{path} contains {encoding}. Save it as UTF-8 and retry.") from None


def instruction_block(content_root: str) -> str:
    """The canonical block, with its content policy line rendered from content_root."""
    return _instruction_template().replace(POLICY_PLACEHOLDER, policy_import(content_root))


def antigravity_block(content_root: str) -> str:
    """The canonical block with its policy line in Antigravity's include syntax."""
    include = f"@[Knowledge base policy]({_policy_path(content_root)})"
    return _instruction_template().replace(POLICY_PLACEHOLDER, include)


def antigravity_rule() -> str:
    """The Antigravity rule file that runs kb outside the terminal sandbox."""
    return resources.files("kb").joinpath("data/antigravity-rule.md").read_text(encoding="utf-8")


def is_antigravity_rule(text: str) -> bool:
    """Whether a rule file has the packaged frontmatter, so setup may update it."""
    return _frontmatter(text) == _frontmatter(antigravity_rule())


def _frontmatter(text: str) -> list[str]:
    """The lines before the second `---`, or every line when there is none."""
    lines = text.splitlines()
    return lines[: lines.index("---", 1)] if "---" in lines[1:] else lines


def instruction_block_without_policy() -> str:
    """The canonical block without its content policy clause."""
    return _instruction_template().replace(POLICY_CLAUSE, "")


def _instruction_template() -> str:
    """The packaged instruction block, with its content policy placeholder."""
    return resources.files("kb").joinpath("data/instructions.md").read_text(encoding="utf-8")


def policy_import(content_root: str) -> str:
    """An import of the content AGENTS.md, which Claude Code loads and other hosts read as a path.

    Claude Code takes a backslash before each space in an import path, so spaces are escaped.
    """
    return "@" + _policy_path(content_root).replace(" ", "\\ ")


def _policy_path(content_root: str) -> str:
    """The path of the content AGENTS.md, which must fit on one line."""
    if any(character in content_root for character in "\r\n\0"):
        raise KbError("the content path must not contain a line break or NUL")
    return Path(content_root).joinpath("AGENTS.md").as_posix()


def allow_claude(platform: str) -> str:
    """The Claude Code settings fragment for the shell tools available on this platform."""
    return json.dumps({"permissions": {"allow": list(claude_rules(platform))}}, indent=2) + "\n"


def claude_shell_tools(platform: str) -> tuple[str, ...]:
    """The Claude Code shell tools available on this platform."""
    if platform == WINDOWS:
        return ("Bash", "PowerShell")
    return ("Bash",)


def claude_rules(platform: str) -> tuple[str, ...]:
    """The Claude Code allow rules for each working command and available shell tool."""
    return tuple(
        f"{tool}(kb {command} *)"
        for tool in claude_shell_tools(platform)
        for command in WORKING_COMMANDS
    )


def allow_codex() -> str:
    """The Codex rules file that allows the working-agent commands."""
    lines = [CODEX_RULES_HEADER]
    lines.extend(codex_rule(command) for command in WORKING_COMMANDS)
    return "\n".join(lines) + "\n"


def codex_rule(command: str) -> str:
    """Render one managed prefix rule."""
    return f'prefix_rule(pattern = {json.dumps(["kb", *command.split()])}, decision = "allow")'


def allow_antigravity(platform: str) -> str:
    """The Antigravity permissions for the working-agent commands, one per line."""
    return "\n".join(antigravity_permissions(platform)) + "\n"


def antigravity_permissions(platform: str) -> tuple[str, ...]:
    """The Antigravity command permission for each working command.

    A plain target matches the start of a command. In a Windows shell it must match the whole
    line, so Windows needs a pattern that also covers the arguments.
    """
    if platform == WINDOWS:
        return tuple(f"command(regex:kb {command}( .*)?)" for command in WORKING_COMMANDS)
    return tuple(f"command(kb {command})" for command in WORKING_COMMANDS)


def check_hook_path(kb_path: str) -> None:
    """Refuse a kb path that the hook script cannot quote."""
    if any(character in kb_path for character in UNQUOTABLE):
        raise KbError("the kb path must not contain a single quote, a line break, or NUL")


def version_line_ok(output: str) -> bool:
    """Whether a kb executable's --version output is `kb` followed by a version."""
    return VERSION_OUTPUT.fullmatch(output) is not None


def hook_script(kb_path: str) -> str:
    """The pre-commit script that calls kb by its absolute path."""
    check_hook_path(kb_path)
    return f"#!/bin/sh\n{HOOK_MARKER}\nexec '{kb_path}' hook pre-commit \"$@\"\n"


def is_managed(data: bytes) -> bool:
    """Whether a hook file was installed by kb setup: its second line is the marker."""
    lines = data.decode("utf-8", errors="replace").splitlines()
    return len(lines) >= 2 and lines[1] == HOOK_MARKER


def hook_action(existing: ExistingHook, script: str) -> HookAction:
    """The action for the hook path, given what occupies it and the wanted script."""
    if existing.kind == "absent":
        return HookAction.INSTALL
    if existing.kind == "file" and is_managed(existing.data):
        same = existing.data == script.encode("utf-8")
        return HookAction.UNCHANGED if same else HookAction.UPDATE
    return HookAction.REFUSE_FOREIGN


def toml_string(value: str) -> str:
    """A TOML basic string for value, with backslashes and quotes escaped."""
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise KbError("the content path must not contain a control character")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def set_content(text: str, value: str) -> str:
    """The config text with its top-level content key set to value, and no other byte changed.

    The old and new text must parse as TOML, and they must differ only in the content key.
    Raises KbError for text that cannot be edited that way.
    """
    before = _parse(text)
    lines = text.splitlines(keepends=True)
    assignment = f"content = {toml_string(value)}"
    first_table = toml_edit.first_table_line(lines)
    index = _top_level_content_line(lines, first_table)
    if index is not None:
        line = lines[index]
        body = line.rstrip("\r\n")
        bom, _ = corpus.split_bom(body)
        lines[index] = bom + assignment + line[len(body) :]
        result = "".join(lines)
    else:
        if "content" in before:
            raise KbError("the content key must be a single-line basic string")
        result = toml_edit.insert_line(text, lines, first_table, assignment)
    _verify(before, _parse(result), value)
    return result


def _top_level_content_line(lines: list[str], limit: int) -> int | None:
    """The index of a single-line content assignment before the first table header, if any."""
    for index in range(limit):
        candidate = corpus.strip_bom(lines[index])
        if CONTENT_LINE.fullmatch(candidate.rstrip("\r\n")) and toml_edit.is_statement_boundary(
            lines, index
        ):
            return index
    return None


def _parse(text: str) -> dict[str, Any]:
    """The config text as TOML data, or KbError."""
    try:
        return tomllib.loads(corpus.strip_bom(text))
    except tomllib.TOMLDecodeError as error:
        raise KbError(f"the file is not valid TOML: {error}") from None


def _verify(before: dict[str, Any], after: dict[str, Any], value: str) -> None:
    """Require the edit to set the content key and to change nothing else."""
    if after.get("content") != value:
        raise KbError("the content key did not take the new value")
    if _other_keys(before) != _other_keys(after):
        raise KbError("the edit would change keys other than content")


def _other_keys(data: dict[str, Any]) -> dict[str, Any]:
    """The top-level keys other than content."""
    return {key: value for key, value in data.items() if key != "content"}
