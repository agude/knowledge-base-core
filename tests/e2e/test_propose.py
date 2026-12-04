"""End-to-end tests for proposal filing and the target review queue."""

import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from .harness import HOLD_KERNEL_LOCK, Kb

WROTE = re.compile(r"Wrote: questions/open/([0-9]{8}T[0-9]{6}-[0-9a-f]{8}\.md)\n")


def _proposal(kb: Kb, target: str, title: str = "Update the external rules") -> str:
    """Write one proposal and return its content-relative question path."""
    result = kb(
        "propose",
        "--title",
        title,
        "--target",
        target,
        "--body",
        "Add a focused review rule.",
    )
    assert result.returncode == 0, result.stderr
    match = WROTE.fullmatch(result.stdout)
    assert match is not None
    return f"questions/open/{match.group(1)}"


def _install_hook(kb: Kb) -> Path:
    """Install the same pre-commit hook used by the host setup."""
    hook = kb.content / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m kb hook pre-commit\n', encoding="utf-8")
    hook.chmod(0o755)
    return hook


def test_writes_and_commits_a_proposal_through_the_pre_commit_hook(git_kb: Kb) -> None:
    _install_hook(git_kb)
    staged = git_kb.content / "unrelated.txt"
    staged.write_text("Keep this staged.\n", encoding="utf-8")
    git_kb.git("add", "unrelated.txt")

    result = git_kb(
        "propose",
        "--title",
        "Update the external rules",
        "--target",
        "~/Projects/other:AGENTS.md",
        "--body",
        "-",
        stdin="Add a focused review rule.\r\n",
    )

    assert result.returncode == 0, result.stderr
    match = WROTE.fullmatch(result.stdout)
    assert match is not None
    relative = f"questions/open/{match.group(1)}"
    text = (git_kb.content / relative).read_text(encoding="utf-8")
    assert "kind: proposal\n" in text
    assert 'target: "~/Projects/other:AGENTS.md"\n' in text
    assert "context:" not in text
    assert text.endswith("Add a focused review rule.\n\n")
    assert git_kb.git("log", "-1", "--format=%s") == "Propose: Update the external rules\n"
    assert git_kb.git("show", "--name-only", "--format=", "HEAD").split() == [relative]
    assert git_kb.git("status", "--porcelain") == "A  unrelated.txt\n"


@pytest.mark.parametrize(
    "target_factory",
    [
        pytest.param(lambda kb, tmp: str(tmp / "external" / "AGENTS.md"), id="absolute"),
        pytest.param(lambda kb, tmp: f"{tmp / 'other-repo'}:src/module.py", id="repo-relative"),
    ],
)
def test_preserves_external_target_forms_even_when_target_is_missing(
    git_kb: Kb, tmp_path: Path, target_factory: Callable[[Kb, Path], str]
) -> None:
    target = target_factory(git_kb, tmp_path)

    relative = _proposal(git_kb, target)

    text = (git_kb.content / relative).read_text(encoding="utf-8")
    assert f'target: "{target}"\n' in text
    assert not Path(target.split(":", 1)[0]).exists()


@pytest.mark.parametrize(
    ("target", "environment", "message"),
    [
        pytest.param("", {}, "blank", id="blank"),
        pytest.param("  \t", {}, "blank", id="whitespace-only"),
        pytest.param("rules/AGENTS.md", {}, "absolute path", id="bare-relative"),
        pytest.param("../rules/AGENTS.md", {}, "'..'", id="traversal"),
        pytest.param("~/knowledge/page.md", {"HOME": "content"}, "content areas", id="tilde-kb"),
        pytest.param("/tmp/other/AGENTS.md\n", {}, "control character", id="control"),
    ],
)
def test_refuses_invalid_or_internal_targets_without_writing(
    git_kb: Kb,
    target: str,
    environment: dict[str, str],
    message: str,
) -> None:
    before_head = git_kb.git("rev-parse", "HEAD")
    before_status = git_kb.git("status", "--porcelain")
    actual_environment = {
        key: str(git_kb.content) if value == "content" else value
        for key, value in environment.items()
    }

    result = git_kb(
        "propose",
        "--title",
        "Rejected target",
        "--target",
        target,
        "--body",
        "A safe proposal.",
        env=actual_environment,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert message in result.stderr
    assert git_kb.git("rev-parse", "HEAD") == before_head
    assert git_kb.git("status", "--porcelain") == before_status
    assert not list((git_kb.content / "questions/open").glob("*Rejected*"))


@pytest.mark.parametrize("area", ["knowledge", "sources", "observations", "questions"])
def test_refuses_absolute_targets_in_every_content_area(git_kb: Kb, area: str) -> None:
    target = str(git_kb.content / area / "nested" / "file.md")

    result = git_kb(
        "propose", "--title", "Internal target", "--target", target, "--body", "No write."
    )

    assert result.returncode == 1
    assert "content areas" in result.stderr
    assert result.stdout == ""
    assert git_kb.git("status", "--porcelain") == ""


def test_allows_the_content_root_agents_file(git_kb: Kb) -> None:
    relative = _proposal(git_kb, str(git_kb.content / "AGENTS.md"))

    assert 'target: "' + str(git_kb.content / "AGENTS.md") + '"' in (
        git_kb.content / relative
    ).read_text(encoding="utf-8")


def test_refuses_a_symlink_target_that_resolves_into_the_content_repository(
    git_kb: Kb, tmp_path: Path
) -> None:
    alias = tmp_path / "questions-link"
    alias.symlink_to(git_kb.content / "questions", target_is_directory=True)
    before_status = git_kb.git("status", "--porcelain")

    result = git_kb(
        "propose",
        "--title",
        "Symlink target",
        "--target",
        str(alias / "AGENTS.md"),
        "--body",
        "No write.",
    )

    assert result.returncode == 1
    assert "content areas" in result.stderr
    assert git_kb.git("status", "--porcelain") == before_status


def test_secret_refusal_and_rejected_commit_leave_no_proposal_or_staging(git_kb: Kb) -> None:
    secret = 'password = "hunter2hunter2"'
    refused = git_kb(
        "propose",
        "--title",
        "Secret proposal",
        "--target",
        "~/Projects/other:AGENTS.md",
        "--body",
        secret,
    )
    assert refused.returncode == 1
    assert "at body line 1" in refused.stderr
    assert secret not in refused.stderr
    assert git_kb.git("status", "--porcelain") == ""

    hook = git_kb.content / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'hook rejected the commit' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    before_head = git_kb.git("rev-parse", "HEAD")

    rejected = git_kb(
        "propose",
        "--title",
        "Rejected commit",
        "--target",
        "~/Projects/other:AGENTS.md",
        "--body",
        "This should roll back.",
    )

    assert rejected.returncode == 1
    assert rejected.stdout == ""
    assert "hook rejected the commit" in rejected.stderr
    assert git_kb.git("rev-parse", "HEAD") == before_head
    assert git_kb.git("status", "--porcelain") == ""
    assert list((git_kb.content / "questions/open").glob("2026*")) == [
        git_kb.content / "questions/open/20261001T090000-bbbb2222.md"
    ]


def test_writer_lock_blocks_proposals_before_publication(git_kb: Kb) -> None:
    before_questions = sorted(
        path.name for path in (git_kb.content / "questions/open").glob("*.md")
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_KERNEL_LOCK, str(git_kb.content / ".git" / "kb.lock")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert holder.stdin is not None
    assert holder.stdout is not None
    try:
        assert holder.stdout.readline() == "locked\n"
        result = git_kb(
            "propose",
            "--title",
            "Blocked proposal",
            "--target",
            "~/Projects/other:AGENTS.md",
            "--body",
            "Wait for the lock.",
            env={"KB_LOCK_WAIT": "0"},
        )
    finally:
        holder.stdin.close()
        assert holder.wait(timeout=10) == 0

    assert result.returncode == 1
    assert result.stdout == ""
    assert "content repository is busy" in result.stderr
    assert sorted(path.name for path in (git_kb.content / "questions/open").glob("*.md")) == (
        before_questions
    )
    assert git_kb.git("status", "--porcelain") == ""


def test_questions_keeps_proposals_in_the_explicit_target_queue(git_kb: Kb) -> None:
    relative = _proposal(git_kb, "~/Projects/other:AGENTS.md")
    gap = git_kb(
        "gap",
        "--title",
        "Update the external rules",
        "--body",
        "The existing rules do not cover this case.",
        "--context",
        "infra",
    )

    default = git_kb("questions")
    all_questions = git_kb("questions", "--all")
    scoped = git_kb("questions", "--context", "infra")
    scoped_all = git_kb("questions", "--all", "--context", "infra")
    proposals = git_kb("questions", "--kind", "proposal")
    scoped_proposals = git_kb("questions", "--kind", "proposal", "--context", "infra")

    assert (
        gap.returncode
        == default.returncode
        == all_questions.returncode
        == scoped.returncode
        == scoped_all.returncode
        == 0
    )
    assert "1 proposal queued (kb questions --kind proposal)" in default.stdout
    assert "1 proposal queued (kb questions --kind proposal)" in all_questions.stdout
    assert "proposal queued" not in scoped.stdout
    assert "proposal queued" not in scoped_all.stdout
    assert relative not in default.stdout + all_questions.stdout + scoped.stdout + scoped_all.stdout
    assert "Update the external rules" in git_kb("questions", "--kind", "gap").stdout
    assert f"Target: ~/Projects/other:AGENTS.md\n{relative}" in proposals.stdout
    assert scoped_proposals.stdout == "No proposals match.\n"


def test_proposals_do_not_appear_in_evidence_recall_or_dispute_annotations(git_kb: Kb) -> None:
    relative = "questions/open/proposal-only.md"
    path = git_kb.content / relative
    path.write_text(
        "---\ntitle: Proposal only\nkind: proposal\n"
        'target: "knowledge/infra/nas.md#restart-order"\n---\n\n'
        "proposalonlytoken change the restart order.\n",
        encoding="utf-8",
    )

    found = git_kb("evidence", "proposalonlytoken")
    recalled = git_kb("recall", "proposalonlytoken")
    read_article = git_kb("read", "knowledge/infra/nas.md#restart-order")
    recalled_article = git_kb("recall", "restart", "order", "Traefik")

    assert relative not in found.stdout
    assert relative not in recalled.stdout
    assert relative not in recalled_article.stdout
    assert "Disputed: Proposal only" not in read_article.stdout
    assert "Disputed: Proposal only" not in recalled_article.stdout


def test_proposal_resolve_records_applied_and_rejected_outcomes(git_kb: Kb) -> None:
    applied_path = _proposal(git_kb, "~/Projects/other:AGENTS.md", "Applied rule")

    applied = git_kb("resolve", applied_path, "--applied", "Added the review rule.")

    assert applied.returncode == 0, applied.stderr
    applied_relative = applied_path.replace("questions/open/", "questions/resolved/")
    applied_text = (git_kb.content / applied_relative).read_text(encoding="utf-8")
    assert "resolution: applied\n" in applied_text
    assert "applied:" not in applied_text.split("---", 2)[1]
    assert applied_text.endswith("## Resolution (2026-10-26)\n\nAdded the review rule.\n")

    rejected_path = _proposal(git_kb, "~/Projects/other:AGENTS.md", "Rejected rule")
    rejected = git_kb("resolve", rejected_path, "--obsolete")

    assert rejected.returncode == 0, rejected.stderr
    rejected_relative = rejected_path.replace("questions/open/", "questions/resolved/")
    rejected_text = (git_kb.content / rejected_relative).read_text(encoding="utf-8")
    assert "resolution: obsolete\n" in rejected_text
    assert rejected_text.endswith(
        "## Resolution (2026-10-26)\n\nRejected during proposal review.\n"
    )


def test_applied_stdin_keeps_multiline_and_trailing_newline_in_resolution_section(
    git_kb: Kb,
) -> None:
    proposal_path = _proposal(git_kb, "~/Projects/other:AGENTS.md", "Applied multiline rule")
    applied_note = "Added the first rule.\nAdded the second rule.\n"

    result = git_kb("resolve", proposal_path, "--applied", "-", stdin=applied_note)

    assert result.returncode == 0, result.stderr
    resolved_path = proposal_path.replace("questions/open/", "questions/resolved/")
    resolved_text = (git_kb.content / resolved_path).read_text(encoding="utf-8")
    assert "applied:" not in resolved_text.split("---", 2)[1]
    assert resolved_text.endswith(
        "## Resolution (2026-10-26)\n\nAdded the first rule.\nAdded the second rule.\n\n"
    )


def test_proposal_rejection_accepts_a_custom_answer(git_kb: Kb) -> None:
    proposal_path = _proposal(git_kb, "~/Projects/other:AGENTS.md", "Rejected with reason")
    reason = "The target already has this rule."

    result = git_kb("resolve", proposal_path, "--answer", reason, "--obsolete")

    assert result.returncode == 0, result.stderr
    resolved_path = proposal_path.replace("questions/open/", "questions/resolved/")
    resolved_text = (git_kb.content / resolved_path).read_text(encoding="utf-8")
    assert "resolution: obsolete\n" in resolved_text
    assert resolved_text.endswith(f"## Resolution (2026-10-26)\n\n{reason}\n")


def test_resolve_refuses_proposal_and_gap_outcomes_used_on_the_wrong_kind(git_kb: Kb) -> None:
    proposal_path = _proposal(git_kb, "~/Projects/other:AGENTS.md")
    normal = git_kb("resolve", proposal_path, "--answer", "A proposal rejection reason.")
    gap = git_kb(
        "resolve",
        "questions/open/20261001T090000-bbbb2222.md",
        "--applied",
        "Wrong kind.",
    )
    answer_destination = git_kb(
        "resolve",
        proposal_path,
        "--answer",
        "A gap answer.",
        "--destination",
        "knowledge/infra/nas.md#restart-order",
    )
    missing_obsolete_answer = git_kb(
        "resolve", "questions/open/20261001T090000-bbbb2222.md", "--obsolete"
    )

    assert (
        normal.returncode
        == gap.returncode
        == answer_destination.returncode
        == missing_obsolete_answer.returncode
        == 1
    )
    assert "exactly one of --destination and --obsolete is required" in normal.stderr
    assert "--applied is only valid for proposals" in gap.stderr
    assert "proposals do not accept --destination" in answer_destination.stderr
    assert (
        "--obsolete for gaps and conflicts requires --answer TEXT" in missing_obsolete_answer.stderr
    )
    assert (git_kb.content / proposal_path).is_file()
    assert git_kb.git("status", "--porcelain") == ""
