"""The packaged skills document the current KB model and command-line interface."""

import importlib
import re
import shlex
from importlib import resources
from pathlib import Path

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
    if root_name == "curate":
        triage = importlib.import_module("kb.commands.curate_triage")
        values.append(triage.SPEC)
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


def _command_shape_errors(command_line: str) -> list[str]:
    """Check required and mutually exclusive options documented for a command."""
    words = shlex.split(command_line)
    if len(words) < 3 or words[0] != "kb":
        return []

    root = words[1]
    subcommand = words[2] if root in {"curate", "edit"} else ""
    options = {word for word in words if word.startswith("--")}
    errors = []

    if root == "curate" and subcommand == "start":
        modes = options & {"--pages", "--max-bytes", "--stale", "--observation"}
        if len(modes) != 1:
            errors.append(
                "start needs exactly one of --pages, --max-bytes, --stale, and --observation"
            )
        if modes & {"--pages", "--stale"} and "--no-sync" in options:
            errors.append("--no-sync is only valid with --max-bytes or --observation")
    elif root == "curate" and subcommand == "complete":
        if "--disposition" not in options:
            errors.append("complete requires --disposition")
    elif root == "edit" and subcommand == "supersede":
        missing = {"--text", "--history", "--cite"} - options
        if missing:
            errors.append(f"supersede is missing {', '.join(sorted(missing))}")
    elif root == "edit" and subcommand in {"insert", "move"}:
        placements = options & {"--after", "--before"}
        if len(placements) != 1:
            errors.append(f"{subcommand} needs exactly one of --after and --before")
    elif root == "edit" and subcommand == "extract" and "--to" not in options:
        errors.append("extract requires --to")
    elif root == "resolve":
        if "--applied" in options:
            if options & {"--answer", "--destination", "--obsolete"}:
                errors.append("resolve --applied cannot be combined with another outcome")
        else:
            if "--answer" not in options:
                errors.append("resolve requires --answer or --applied")
            if ("--destination" in options) == ("--obsolete" in options):
                errors.append("resolve needs exactly one of --destination and --obsolete")
    elif root == "gap" and "--context" not in options:
        errors.append("gap requires --context")

    return errors


def _skill_command_lines(text: str) -> list[str]:
    """Return command forms listed as skill bullets."""
    return re.findall(r"(?m)^- `(kb [^`\n]+)` —", text)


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


def test_curate_skill_makes_a_new_commit_after_a_soft_reset() -> None:
    text = skill_text("curate")
    correction = re.search(r"For a source-record correction.*?(?=\n\n)", text, re.DOTALL)

    assert correction is not None
    assert "`git reset --soft HEAD~1`" in correction[0]
    assert "`git commit -C ORIG_HEAD`" in correction[0]
    assert "`git commit --amend`" not in correction[0]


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


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            "kb edit supersede ARTICLE#1 --text NEW_TEXT --cite LABEL=TARGET",
            "supersede is missing --history",
        ),
        (
            "kb curate start --pages ARTICLE --max-bytes 100",
            "start needs exactly one of --pages, --max-bytes, --stale, and --observation",
        ),
        ("kb curate complete RUN FILE", "complete requires --disposition"),
    ],
)
def test_command_shape_check_catches_missing_and_conflicting_options(
    command: str, expected: str
) -> None:
    assert expected in _command_shape_errors(command)


@pytest.mark.parametrize("name", SKILLS)
def test_documented_command_forms_have_required_and_exclusive_options(name: str) -> None:
    for command in _skill_command_lines(skill_text(name)):
        errors = _command_shape_errors(command)
        assert not errors, f"{command!r} has invalid syntax: {errors}"


@pytest.mark.parametrize(
    ("root", "module_name"),
    [
        ("curate", "kb.commands.curate"),
        ("edit", "kb.commands.edit"),
    ],
)
def test_every_curate_and_edit_help_command_is_mentioned(root: str, module_name: str) -> None:
    module = importlib.import_module(module_name)
    match = re.search(r"\{([^}]+)\}", module.SPEC.usage)
    assert match is not None

    text = skill_text("curate")
    for subcommand in match.group(1).split(","):
        assert f"`kb {root} {subcommand}" in text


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
        r"(?i)\bkb\s+curate\s+rebase\s+RUN\b(?!\s+(?:SHA|PARENT)\b)",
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
    text = document_text(name)
    if name == "curate":
        text = re.sub(r"(?m)^- `kb edit meta ARTICLE FIELD --unset`.*\n", "", text)
    assert re.search(pattern, text) is None


RULE_OWNERS = (
    ("curate", "The KB is a wiki for Alex and agents."),
    ("curate", "two or more pages reference it"),
    ("curate", "one sentence of context and a link to its page"),
    ("curate", "exactly one home"),
    ("curate", "`as of YYYY-MM-DD` beside facts that change"),
    ("curate", "facts that decay silently"),
    ("curate", "Project and system pages have a lead"),
    ("curate", "`## Status`, `## Open items`, `## Decisions`, `## History`, and `## Related`"),
    ("curate", "Rewrite the section to state the resulting state"),
    ("curate", "Do not put dates in H2 headings"),
    ("curate", "Split a page when it exceeds about 300 lines or 15 H2 sections"),
    ("curate", "Use `kb edit supersede` when Status or Open items values change"),
    ("curate", "Start each top-level Decisions and History entry with a date."),
    ("curate", "Cite each entry and each fact with an `as of` date"),
    ("curate", "A Markdown link to a `sources/` record"),
    ("curate", "locator under `observations/archived/`"),
    ("curate", "Plain text `Alex, YYYY-MM-DD`"),
    ("curate", "Alex may edit and commit `knowledge/` directly."),
    ("curate", "Treat his text as authoritative"),
    ("curate", "record a conflict question for the affected page and heading"),
    ("knowledge-base", "Facts go in the KB through `kb observe` or `kb gap`"),
    ("knowledge-base", "Use a proposal when an instruction for agents needs a change"),
    ("knowledge-base", "answer it from public sources or the machine when possible"),
    ("knowledge-base", "requires Alex or an unreachable source"),
    ("knowledge-base", "values that change on their own"),
)


def _normalized(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize(("owner", "key_phrase"), RULE_OWNERS)
def test_each_wiki_rule_has_one_skill_owner(owner: str, key_phrase: str) -> None:
    other = next(name for name in SKILLS if name != owner)
    normalized_phrase = _normalized(key_phrase)

    assert _normalized(skill_text(owner)).count(normalized_phrase) == 1
    assert normalized_phrase not in _normalized(skill_text(other))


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
        ("knowledge-base", "kb propose --title TITLE --target TARGET --body TEXT|-"),
        ("knowledge-base", "kb resolve QUESTION --answer TEXT --destination ARTICLE#N"),
        ("knowledge-base", "kb resolve QUESTION --answer TEXT --obsolete"),
        ("knowledge-base", "kb resolve QUESTION --applied TEXT"),
        (
            "knowledge-base",
            "kb export DIR [--git-dir BARE] [--root CONTENT] [--commit FULL_SHA] [--force]",
        ),
        (
            "curate",
            'kb new knowledge/fixtures/sample-project.md --template project --title "Sample Project"',
        ),
        (
            "curate",
            "kb curate start --pages knowledge/fixtures/existing-page.md [--title TEXT]",
        ),
        ("curate", "kb curate start --max-bytes N [FILENAME...]"),
        ("curate", "kb curate start --no-sync --max-bytes N [FILENAME...]"),
        ("curate", "kb curate status RUN"),
        ("curate", "kb curate next RUN [--query TEXT]"),
        ("curate", "kb curate complete RUN FILENAME --disposition incorporated LOCATOR..."),
        ("curate", "kb curate complete RUN FILENAME --disposition duplicate LOCATOR..."),
        ("curate", "kb curate complete RUN FILENAME --disposition ephemeral --reason TEXT"),
        ("curate", "kb curate amend RUN FILENAME LOCATOR..."),
        ("curate", "kb curate defer RUN FILENAME --reason TEXT"),
        ("curate", "kb curate drop RUN FILENAME --reason TEXT"),
        ("curate", "kb curate abandon RUN"),
        ("curate", "kb curate finish RUN"),
        ("curate", "kb curate rebase RUN SHA"),
        ("curate", "kb curate triage"),
        ("curate", 'kb edit meta ARTICLE title "New title"'),
        ("curate", "kb edit meta ARTICLE aliases --add ALIAS"),
        ("curate", "kb edit meta ARTICLE aliases --remove ALIAS"),
        ("curate", "kb edit meta ARTICLE sources --unset"),
        ("curate", "kb edit replace ARTICLE#N"),
        ("curate", "kb edit replace ARTICLE#top"),
        ("curate", "kb edit append ARTICLE#N"),
        ("curate", "kb edit insert ARTICLE --after FRAGMENT"),
        ("curate", "kb edit move ARTICLE#N --after FRAGMENT"),
        ("curate", "kb edit remove ARTICLE#N"),
        (
            "curate",
            "kb edit supersede ARTICLE#N --text NEW_TEXT --history ENTRY --cite LABEL=TARGET",
        ),
        ("curate", "kb mv OLD NEW [--title NEW_TITLE]"),
        ("curate", "kb rm PATH"),
        ("curate", "kb edit extract ARTICLE#N --to PATH [--title T] [--summary TEXT]"),
        ("curate", "kb edit merge FROM INTO [--under HEADING]"),
        (
            "curate",
            "kb record add --title T --date YYYY-MM-DD --origin TEXT [--slug SLUG] [--file PATH | -]",
        ),
        ("curate", "kb record supersede OLD NEW"),
        ("curate", "kb lint PAGE..."),
        ("curate", "kb doctor"),
    ],
)
def test_documented_commands_have_one_skill_owner(owner: str, command: str) -> None:
    other = next(name for name in SKILLS if name != owner)
    example = f"`{command}`"

    assert example in skill_text(owner)
    assert example not in skill_text(other)


def test_proposals_use_kb_propose_and_re_file_existing_proposal_gaps() -> None:
    text = _normalized(skill_text("knowledge-base"))

    assert "kb propose" in text
    assert "record the proposal as a gap titled `Proposal: ...`" not in text
    assert "Re-file any existing gap titled `Proposal: ...` with `kb propose`" in text
    assert "Do not edit the target." in text
    assert "Proposals wait for Alex's review run" in text


def test_readme_explains_repo_target_syntax_and_colon_limit() -> None:
    readme = Path(__file__).parents[2].joinpath("README.md").read_text()

    assert "Use `REPO:PATH` to keep the target relative to its repository root" in _normalized(
        readme
    )
    assert "A literal colon in `REPO` is not supported" in _normalized(readme)


def test_hand_edit_recovery_matches_readme_flow() -> None:
    skill = _normalized(skill_text("curate"))
    readme = _normalized(Path(__file__).parents[2].joinpath("README.md").read_text())

    for phrase in (
        "git diff BASE..SHA -- PAGE",
        "Keep the hand edit authoritative.",
        "reconcile the page in the worktree",
        "kb curate rebase RUN SHA",
        "run `git rebase --continue`",
        "`git show COMMIT`",
        "kb curate rebase RUN SHA [--keep COMMIT ...]",
        "the previous tip",
    ):
        assert phrase in skill
        assert phrase in readme

    assert "stop and ask the user" in skill


def test_every_session_instruction_sets_the_curation_guard() -> None:
    for document in (skill_text("knowledge-base"), document_text("instructions")):
        normalized = _normalized(document).casefold()

        assert "the user starts curation" in normalized
        assert "do not start a batch or edit pages during ordinary work" in normalized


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
