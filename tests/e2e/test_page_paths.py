"""Move and remove knowledge pages in fixture curation batches."""

import os
from pathlib import Path

from .harness import Kb
from .test_page_batch import _ok, _refused

OLD = "knowledge/user/finances.md"
NEW = "knowledge/money/finances.md"
NEARBY = "knowledge/user/taxes.md"
INBOUND = "knowledge/projects/budget.md"
OPEN = "questions/open/20261001T090000-bbbb2222.md"
RESOLVED = "questions/resolved/20260915T120000-cccc3333.md"
SOURCE = "sources/vendor-guide.md"


def _page(title: str, body: str) -> str:
    return f"---\ntitle: {title}\nupdated: 2026-10-20\n---\n\n# {title}\n\n{body}"


def _write(kb: Kb, path: str, text: str) -> Path:
    file = kb.content / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(text.encode())
    return file


def _seed(kb: Kb) -> None:
    kb.git("add", "--all")
    kb.git("commit", "-qm", "Prepare page paths")


def test_move_updates_relative_links_and_question_context_in_one_batch(git_kb: Kb) -> None:
    kb = git_kb
    article = _page(
        "Finances",
        "[Taxes](taxes.md) [Self](./finances.md#budget) [Anchor](#budget)\n\n"
        "## Budget\n\n"
        "A fact.[^note]\n\n"
        "[^note]: [Receipt](../../sources/vendor-guide.md)\n",
    ).replace("updated:", 'aliases:\n  - "Personal finance"\nupdated:')
    original = _write(kb, OLD, "\ufeff" + article.replace("\n", "\r\n"))
    if os.name != "nt":
        original.chmod(0o744)
    _write(kb, NEARBY, _page("Taxes", "[Finances](finances.md#budget)\n"))
    inbound = _write(
        kb,
        INBOUND,
        _page(
            "Project budget",
            '[Budget][plan] [Again][plan] [Other](<../user/finances.md#budget> "Title")\n\n'
            "> [Multiline](\n>   ../user/finances.md#budget\n> )\n\n"
            '[plan]:\n  ../user/finances.md#budget "Reference title"\n\n'
            "`[example](../user/finances.md#budget)`\n",
        ),
    )
    question = _write(kb, OPEN, f'---\ntitle: Open\ncontext: "{OLD}"\n---\n\nBody.\n')
    shorthand = _write(kb, "questions/open/second.md", '---\ncontext: "./user/finances.md"\n---\n')
    resolved = _write(kb, RESOLVED, f'---\ncontext: "{OLD}"\n---\n\n[Old](../../{OLD})\n')
    source = _write(kb, SOURCE, f"[Old](../{OLD})\n")
    exempt = {file: file.read_bytes() for file in (resolved, source)}
    _seed(kb)
    before = kb.git("rev-parse", "HEAD")

    _refused(kb, ("mv", OLD, NEW), "start a batch")
    _ok(kb, "curate", "start", "--pages", OLD)
    _refused(kb, ("mv", OLD, NEARBY), "path already exists")
    _refused(kb, ("mv", OLD, NEW, "--title", "TAXES"), "already used")
    _ok(kb, "mv", OLD, NEW, "--title", "Household finances")

    assert not original.exists()
    moved = kb.content / NEW
    moved_bytes = moved.read_bytes()
    assert moved_bytes.startswith(b'\xef\xbb\xbf---\r\ntitle: "Household finances"\r\n')
    assert b'aliases:\r\n  - "Personal finance"\r\n  - "Finances"\r\n' in moved_bytes
    assert b"[Taxes](../user/taxes.md) [Self](finances.md#budget) [Anchor](#budget)" in moved_bytes
    assert b"[Receipt](../../sources/vendor-guide.md)" in moved_bytes
    if os.name != "nt":
        assert moved.stat().st_mode & 0o777 == 0o744
    assert "[Finances](../money/finances.md#budget)" in (kb.content / NEARBY).read_text()
    assert '[plan]:\n  ../money/finances.md#budget "Reference title"' in inbound.read_text()
    assert ">   ../money/finances.md#budget\n> )" in inbound.read_text()
    assert '[Other](<../money/finances.md#budget> "Title")' in inbound.read_text()
    assert "`[example](../user/finances.md#budget)`" in inbound.read_text()
    assert question.read_text() == f'---\ntitle: Open\ncontext: "{NEW}"\n---\n\nBody.\n'
    assert shorthand.read_text() == f'---\ncontext: "{NEW}"\n---\n'
    assert {file: file.read_bytes() for file in exempt} == exempt
    assert f"{NEW}#title" in _ok(kb, "read", "Finances")
    findings = _ok(kb, "lint", NEW, NEARBY, INBOUND)
    assert ": error:" not in findings
    assert f"{INBOUND}:1: warning: V3:" in findings
    assert kb.git("rev-parse", "HEAD") == before
    assert kb.git("diff", "--cached", "--name-only") == ""

    _ok(kb, "curate", "finish")
    assert kb.git("rev-parse", "HEAD^") == before
    assert kb.git("status", "--porcelain") == ""
    assert f'context: "{NEW}"' in kb.git("show", f"HEAD:{OPEN}")
    assert f"Open question contexts updated:\n- {OPEN}" in kb.git("log", "-1", "--format=%B")


def test_remove_lists_knowledge_backlinks_and_ignores_exempt_files(git_kb: Kb) -> None:
    kb = git_kb
    original = _write(kb, OLD, _page("Finances", "Budget.\n"))
    nearby = _write(kb, NEARBY, _page("Taxes", "[Finances](finances.md)\n"))
    inbound = _write(kb, INBOUND, _page("Project budget", "[Finances](../user/finances.md)\n"))
    resolved = _write(kb, RESOLVED, f"[Old](../../{OLD})\n")
    source = _write(kb, SOURCE, f"[Old](../{OLD})\n")
    _seed(kb)
    before = kb.git("rev-parse", "HEAD")

    _refused(kb, ("rm", OLD), "start a batch")
    _ok(kb, "curate", "start", "--pages", OLD, NEARBY, INBOUND)
    refused = kb("rm", OLD)
    assert refused.returncode == 1
    assert refused.stderr.splitlines() == [
        f"rm: pages link to {OLD}:",
        f"  {INBOUND}",
        f"  {NEARBY}",
    ]
    assert original.is_file()

    nearby.write_text(_page("Taxes", "Budget.\n"), encoding="utf-8")
    inbound.write_text(_page("Project budget", "Budget.\n"), encoding="utf-8")
    _ok(kb, "rm", OLD)
    assert not original.exists()
    assert kb.git("rev-parse", "HEAD") == before
    _ok(kb, "curate", "finish")
    assert kb.git("status", "--porcelain") == ""
    assert resolved.read_text() == f"[Old](../../{OLD})\n"
    assert source.read_text() == f"[Old](../{OLD})\n"


def test_plain_move_preserves_the_original_aliases(git_kb: Kb) -> None:
    text = _page("Finances", "Budget.\n").replace("updated:", 'aliases:\n  - "Money"\nupdated:')
    _write(git_kb, OLD, text)
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", OLD)
    _ok(git_kb, "mv", OLD, NEW)
    assert (git_kb.content / NEW).read_bytes() == text.encode()
