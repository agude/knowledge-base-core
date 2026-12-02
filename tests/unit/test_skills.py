"""The packaged skills document the current KB model and command-line interface."""

import importlib
import re
import shlex
from importlib import resources

import pytest

from kb import args, markdown, registry
from kb.errors import KbError

SKILLS = ("knowledge-base", "curate")
DOCUMENTS = (*SKILLS, "instructions")
INLINE_CODE = re.compile(r"(?<!`)`([^`]+)`(?!`)", re.DOTALL)
SHELL_FENCE = re.compile(r"(?ms)^```(?:sh|shell|bash)[^\n]*\n(.*?)^```")


def document_text(name: str) -> str:
    """The packaged skill or setup instructions."""
    filename = "instructions.md" if name == "instructions" else f"skills/{name}/SKILL.md"
    return resources.files("kb").joinpath("data", filename).read_text(encoding="utf-8")


def skill_text(name: str) -> str:
    """The source package's skill text."""
    return document_text(name)


def kb_options(text: str) -> set[str]:
    """Exclude standalone Git command spans from the broad option check."""

    def keep(match: re.Match[str]) -> str:
        code = match["code"]
        return "" if code is not None and code.startswith("git ") else match[0]

    return set(
        re.findall(
            r"(?<![\w-])--[a-z][a-z-]*\b",
            re.sub(markdown.INLINE_HIDDEN, keep, text, flags=re.DOTALL),
        )
    )


def command_examples(text: str) -> list[str]:
    """Return KB commands in inline code and shell examples."""
    text = text.replace("\r\n", "\n")
    commands = []
    for block in SHELL_FENCE.findall(text):
        pending = ""
        for line in block.splitlines():
            line = line.strip()
            pending += line.removesuffix("\\").strip() + " "
            if line.endswith("\\"):
                continue
            candidate = pending.strip()
            pending = ""
            if candidate.startswith("$ "):
                candidate = candidate[2:]
            if candidate.startswith("kb ") or candidate == "kb":
                commands.append(candidate)

    commands.extend(
        " ".join(match.group(1).split())
        for match in INLINE_CODE.finditer(text)
        if match.group(1).strip().startswith("kb ")
    )
    return commands


def _nested_specs(root_name: str, module: object) -> dict[str, args.Spec]:
    """Map a dispatcher's subcommand words to their argument specs."""
    values = list(vars(module).values())
    if root_name == "edit":
        page = importlib.import_module("kb.commands.page")
        values.extend((page.META_SPEC, page.EXTRACT_SPEC, page.MERGE_SPEC))

    result = {}
    for value in values:
        if not isinstance(value, args.Spec):
            continue
        words = value.usage.split()
        if len(words) > 1 and words[0] == root_name and not words[1].startswith("{"):
            result[words[1]] = value
    return result


def _arguments(command_line: str) -> tuple[args.Spec, list[str]]:
    """Resolve a documented command to the CLI spec and its argument words."""
    words = shlex.split(command_line)
    assert words and words[0] == "kb", command_line
    if len(words) == 1 or words[1] in args.HELP_FLAGS:
        return args.Spec(usage="", summary=""), []

    command = registry.find(words[1])
    module = importlib.import_module(command.run.__module__)
    spec_name = f"{words[1].upper()}_SPEC" if words[1] in {"new", "mv", "rm"} else "SPEC"
    root_spec = vars(module)[spec_name]
    remaining = words[2:]

    if words[1] in {"curate", "edit", "record"} and remaining and not remaining[0].startswith("-"):
        subcommand = remaining[0]
        nested_specs = _nested_specs(words[1], module)
        assert subcommand in nested_specs, f"unknown kb {words[1]} subcommand: {subcommand}"
        return nested_specs[subcommand], remaining[1:]
    return root_spec, remaining


def _check_command(command_line: str) -> None:
    """Check a documented command, subcommand, and every option against its spec."""
    spec, words = _arguments(command_line)
    normalized = [word.strip("[]") for word in words]
    try:
        args.parse(spec, normalized)
    except KbError as error:
        pytest.fail(f"{command_line!r} does not match the CLI spec: {error}")


def registered_options() -> set[str]:
    """All options accepted by the registered root and nested commands."""
    result = set(args.HELP_FLAGS)
    for command in registry.COMMANDS:
        module = importlib.import_module(command.run.__module__)
        specs = [value for value in vars(module).values() if isinstance(value, args.Spec)]
        specs.extend(_nested_specs(command.name, module).values())
        for spec in specs:
            result.update(spec.valued | spec.switches | spec.repeated)
    return result


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("`git reset --soft HEAD~1`", set()),
        ("`git commit --amend` and `kb curate finish --no-push`", {"--no-push"}),
        ("`kb curate finish --typo`", {"--typo"}),
        ("Use `--no-push`.", {"--no-push"}),
    ],
)
def test_skill_option_check_handles_git_command_examples(text: str, expected: set[str]) -> None:
    assert kb_options(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "- Parent\n  - Child: `kb read LOCATOR`",
        "| Action | Command |\n| --- | --- |\n| Read | `kb read LOCATOR` |",
        "```sh\nkb map knowledge/fixtures\n```",
        "`kb read LOCATOR`\r\n`kb map knowledge/fixtures`",
        "e.g. `kb map knowledge/fixtures`",
    ],
    ids=("nested-list", "table", "code", "crlf", "abbreviation"),
)
def test_command_parser_finds_commands_in_markdown_contexts(text: str) -> None:
    commands = command_examples(text)

    assert commands
    for command in commands:
        _check_command(command)


@pytest.mark.parametrize("name", DOCUMENTS)
def test_documented_commands_match_registered_cli_specs(name: str) -> None:
    commands = command_examples(document_text(name))

    assert commands
    for command in commands:
        _check_command(command)


@pytest.mark.parametrize("name", DOCUMENTS)
def test_documented_options_are_registered(name: str) -> None:
    assert kb_options(document_text(name)) <= registered_options()


@pytest.mark.parametrize("name", SKILLS)
def test_each_skill_has_named_front_matter_and_stays_under_500_lines(name: str) -> None:
    lines = skill_text(name).splitlines()

    assert len(lines) < 500
    assert lines[0] == "---"
    end = lines.index("---", 1)
    fields = dict(line.split(":", 1) for line in lines[1:end] if ":" in line)
    assert fields.get("name", "").strip() == name
    assert fields.get("description", "").strip()


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?i)\bttl\b",
        r"(?i)\bverified\b",
        r"(?i)\bkb\s+verify\b",
        r"(?m)^\s*sources\s*:",
        r"(?i)kb-section",
        r"(?i)\bgit\s+stash\b",
        r"(?i)\bkb\s+curate\s+rebase\s+RUN\b(?!\s+SHA\b)",
        r"(?i)\bfreshness\s+labels?\b",
    ],
    ids=(
        "ttl",
        "verified",
        "verify-command",
        "sources-front-matter",
        "section-markers",
        "git-stash",
        "rebase-needs-sha",
        "freshness-labels",
    ),
)
@pytest.mark.parametrize("name", DOCUMENTS)
def test_documents_do_not_teach_retired_rules(name: str, pattern: str) -> None:
    assert re.search(pattern, document_text(name)) is None


RULE_OWNERS = (
    (
        "knowledge-base",
        "The KB is a wiki for Alex and agents. Give each project, system or device, person, organization, place, or recurring topic its own page when two or more pages reference it or when it has changing state. Otherwise, keep it in a section of its parent page.",
    ),
    ("knowledge-base", "Summarize an entity in one sentence of context and a link to its page."),
    ("knowledge-base", "Give each mutable fact exactly one home."),
    ("knowledge-base", "Write `as of YYYY-MM-DD` beside facts that change"),
    ("knowledge-base", "Do not record counts or other facts that decay silently."),
    ("curate", "Project and system pages have a lead followed by these sections"),
    (
        "curate",
        "`## Status`, `## Open items`, `## Decisions`, `## History`, and `## Related`. Keep `## Related` last.",
    ),
    (
        "curate",
        "Replace Status and Open items with `kb edit supersede` when their values change; it moves the superseded value to History as a dated, cited entry.",
    ),
    ("curate", "Cite each Decisions and History entry and each fact with an `as of` date"),
    ("curate", "Date each top-level Decisions and History entry."),
    ("curate", "A Markdown link to a `sources/` record, relative to the article"),
    (
        "curate",
        "An inline-code locator under `observations/archived/`, relative to the content root",
    ),
    ("curate", "Plain text `Alex, YYYY-MM-DD` for a fact Alex supplied."),
    ("curate", "Integrate each update into the section that covers it."),
    ("curate", "Do not put dates in H2 headings."),
    ("curate", "Write the resulting state, not the steps taken."),
    ("curate", "Split a page when it exceeds about 300 lines or 15 H2 sections."),
    ("curate", "Alex may edit and commit `knowledge/` directly."),
    ("curate", "Treat his text as authoritative and never overwrite it."),
    (
        "curate",
        "If new evidence contradicts a hand edit, preserve the hand edit and record an open conflict question",
    ),
    (
        "knowledge-base",
        "A proposed instruction is a question with `kind: proposal` and a target path.",
    ),
    (
        "knowledge-base",
        "Facts belong in the KB. Instructions for agents belong in a skill or the `AGENTS.md` that governs the relevant directory.",
    ),
    (
        "knowledge-base",
        "Before recording a gap, answer it from public sources or the machine when possible.",
    ),
    (
        "knowledge-base",
        "Record only what requires Alex or an unreachable source, and name which person or source is needed.",
    ),
    (
        "knowledge-base",
        "Do not record values that change on their own, such as balances, pay, or prices.",
    ),
)


def _normalized(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize(("owner", "rule"), RULE_OWNERS)
def test_each_wiki_rule_has_one_skill_owner(owner: str, rule: str) -> None:
    other = next(name for name in SKILLS if name != owner)
    normalized_rule = _normalized(rule)

    assert _normalized(skill_text(owner)).count(normalized_rule) == 1
    assert normalized_rule not in _normalized(skill_text(other))


@pytest.mark.parametrize(
    ("owner", "command"),
    [
        ("knowledge-base", "kb recall QUERY..."),
        ("knowledge-base", "kb read LOCATOR..."),
        ("knowledge-base", "kb map [PATH]"),
        ("knowledge-base", "kb links ARTICLE [--mentions]"),
        ("knowledge-base", "kb questions [--context PATH] [--all] [--limit N]"),
        (
            "knowledge-base",
            "kb evidence QUERY... [--kind KIND] [--since DATE] [--until DATE] [--limit N]",
        ),
        ("knowledge-base", "kb observe --title TITLE --body TEXT"),
        ("knowledge-base", "kb gap --title TITLE --body TEXT --context PATH"),
        (
            "knowledge-base",
            "kb gap --title TITLE --body TEXT --context PATH --kind conflict --target ARTICLE#SLUG --claim TEXT=SOURCE --claim TEXT=SOURCE",
        ),
        (
            "knowledge-base",
            "kb resolve QUESTION --answer TEXT [--destination LOCATOR | --obsolete]",
        ),
        ("knowledge-base", "kb export DIR [--git-dir BARE] [--root CONTENT] [--force]"),
        (
            "curate",
            'kb new knowledge/fixtures/sample-project.md --template project --title "Sample Project"',
        ),
        ("curate", "kb edit meta ARTICLE KEY [VALUE... | --unset | --add ALIAS | --remove ALIAS]"),
        ("curate", "kb curate start --pages knowledge/fixtures/sample-project.md [--title TEXT]"),
        ("curate", "kb mv OLD NEW [--title NEW_TITLE]"),
        ("curate", "kb rm PATH"),
        ("curate", "kb edit extract ARTICLE#SECTION --to PATH [--title T] [--summary TEXT]"),
        ("curate", "kb edit merge FROM INTO [--under HEADING]"),
        (
            "curate",
            "kb edit supersede ARTICLE#SECTION --text NEW_TEXT --history ENTRY --cite LABEL=TARGET",
        ),
        (
            "curate",
            "kb record add --title T --date YYYY-MM-DD --origin TEXT [--slug SLUG] [--file PATH | -]",
        ),
        ("curate", "kb record supersede OLD NEW"),
        ("curate", "kb curate abandon RUN"),
        ("curate", "kb lint --stale [N]"),
    ],
)
def test_command_inventory_has_one_line_in_its_skill(owner: str, command: str) -> None:
    other = next(name for name in SKILLS if name != owner)
    line = f"- `{command}` —"

    assert line in skill_text(owner)
    assert line not in skill_text(other)


def test_proposals_use_gap_prefix_until_propose_is_available() -> None:
    text = _normalized(skill_text("knowledge-base"))

    assert "Until kb propose is available in a later release" in text
    assert "record the proposal as a gap titled `Proposal: ...`" in text
    assert "kind: proposal" in text


def test_hand_edit_recovery_matches_readme_flow() -> None:
    text = _normalized(skill_text("curate"))

    assert (
        "When a batch overlaps an upstream hand edit, `kb curate finish` refuses and prints the full commit SHA"
        in text
    )
    assert "git diff BASE..SHA -- PAGE" in text
    assert "kb curate rebase RUN SHA" in text
    assert (
        "resolve the files, stage them, run `git rebase --continue`, then rerun `kb curate rebase RUN SHA`"
        in text
    )
    assert (
        "While a batch commit is unpublished, `kb sync` does not integrate changes and every `kb curate start` mode refuses"
        in text
    )
    assert (
        "the index is clean, every observation is still pending, the manifest is the only dirty worktree path, and no member has a completion, defer, or drop decision"
        in text
    )


def test_examples_use_fixture_paths() -> None:
    for name in SKILLS:
        paths = re.findall(r"\bknowledge/[A-Za-z0-9][A-Za-z0-9_./-]*", skill_text(name))
        assert all(path.startswith("knowledge/fixtures/") for path in paths), paths


def test_setup_instructions_point_to_the_two_skill_roles() -> None:
    text = _normalized(document_text("instructions"))

    assert (
        "Use the packaged `knowledge-base` skill for reading and recording and `curate` for page edits and curation."
        in text
    )
