"""The canonical host text: the instruction block, the policy import, and the allow rules."""

import json
import re
import sys

import pytest

from kb import setup_rules
from kb.errors import KbError

WORKING = (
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
BLOCK_CONTENT = "/data/content"


def test_the_block_has_both_markers_once_and_at_most_twelve_lines() -> None:
    block = setup_rules.instruction_block(BLOCK_CONTENT)
    lines = block.splitlines()

    assert lines[0] == setup_rules.BEGIN_MARKER
    assert lines[-1] == setup_rules.END_MARKER
    assert lines.count(setup_rules.BEGIN_MARKER) == 1
    assert lines.count(setup_rules.END_MARKER) == 1
    assert len(lines) <= setup_rules.MAX_BLOCK_LINES
    assert setup_rules.POLICY_PLACEHOLDER not in block


def test_the_block_names_only_the_working_commands_and_help() -> None:
    block = setup_rules.instruction_block(BLOCK_CONTENT)

    named = re.findall(r"`kb ([a-z-]+)", block)

    assert sorted(named) == sorted({*(command.split()[0] for command in WORKING), "--help"})
    assert all(word not in named for word in ("lint", "sync", "curate", "resolve"))


def test_the_policy_line_is_an_import_of_the_content_policy() -> None:
    assert setup_rules.policy_import("/home/u/Knowledge/content") == (
        "@/home/u/Knowledge/content/AGENTS.md"
    )
    assert setup_rules.policy_import("/home/u/My Notes") == "@/home/u/My\\ Notes/AGENTS.md"
    assert (
        setup_rules.instruction_block(BLOCK_CONTENT).count(
            "Content policy: @/data/content/AGENTS.md"
        )
        == 1
    )


@pytest.mark.parametrize("content_root", ["/a\nb", "/a\rb", "/a\0b"])
def test_a_policy_path_with_a_line_break_or_nul_is_refused(content_root: str) -> None:
    with pytest.raises(KbError, match="line break or NUL"):
        setup_rules.policy_import(content_root)


def test_the_antigravity_block_uses_the_include_syntax_and_keeps_spaces() -> None:
    block = setup_rules.antigravity_block("/home/u/My Notes")

    assert "Content policy: @[Knowledge base policy](/home/u/My Notes/AGENTS.md)\n" in block
    assert block.splitlines()[:-2] == setup_rules.instruction_block("/x").splitlines()[:-2]
    with pytest.raises(KbError, match="line break or NUL"):
        setup_rules.antigravity_block("/a\nb")


def test_the_antigravity_rule_has_the_frontmatter_that_antigravity_requires() -> None:
    rule = setup_rules.antigravity_rule()

    assert rule.startswith("---\ntrigger: always_on\ndescription: ")
    assert "`BypassSandbox` set to true" in rule
    assert setup_rules.is_antigravity_rule(rule + "An older sentence.\n")
    for foreign in ("", "My own notes\n", rule.replace("always_on", "manual")):
        assert not setup_rules.is_antigravity_rule(foreign)


def test_the_antigravity_permissions_cover_exactly_the_working_commands() -> None:
    assert setup_rules.allow_antigravity("darwin").splitlines() == [
        f"command(kb {word})" for word in WORKING
    ]
    assert setup_rules.allow_antigravity("win32").splitlines() == [
        f"command(regex:kb {word}( .*)?)" for word in WORKING
    ]


def test_the_claude_fragment_allows_exactly_the_working_commands() -> None:
    fragment = json.loads(setup_rules.allow_claude(sys.platform))

    assert fragment == {
        "permissions": {
            "allow": [
                f"{tool}(kb {word} *)"
                for tool in setup_rules.claude_shell_tools(sys.platform)
                for word in WORKING
            ]
        }
    }


def test_the_block_without_policy_is_the_canonical_block_minus_its_policy_clause() -> None:
    block = setup_rules.instruction_block(BLOCK_CONTENT)
    bare = setup_rules.instruction_block_without_policy()

    assert "Content policy" not in bare
    assert bare == block.replace(" Content policy: @/data/content/AGENTS.md", "")
    assert bare.splitlines()[0] == setup_rules.BEGIN_MARKER
    assert bare.splitlines()[-1] == setup_rules.END_MARKER


def test_the_codex_rules_allow_exactly_the_working_commands() -> None:
    lines = setup_rules.allow_codex().splitlines()

    assert lines[0].startswith("# ")
    assert lines[1:] == [
        f'prefix_rule(pattern = {json.dumps(["kb", *word.split()])}, decision = "allow")'
        for word in WORKING
    ]


def test_no_rule_approves_a_curator_command_setup_or_the_bare_prefix() -> None:
    text = setup_rules.allow_claude("win32") + setup_rules.allow_codex()
    text += setup_rules.allow_antigravity("linux") + setup_rules.allow_antigravity("win32")

    for word in ("lint", "sync", "curate", "resolve", "setup"):
        assert f"kb {word}" not in text
    assert 'pattern = ["kb"]' not in text
    assert "Bash(kb *)" not in text
    assert "Bash(kb)" not in text
    assert "command(kb)" not in text
