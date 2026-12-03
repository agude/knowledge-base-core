"""Move and remove knowledge pages in fixture curation batches."""

import os
from pathlib import Path

import pytest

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
    question = _write(
        kb,
        OPEN,
        f'---\ntitle: Open\ncontext: "{OLD}"\nkind: conflict\n'
        f'target: "{OLD}#budget"\nclaims:\n'
        '  - {"text": "First", "source": "sources/vendor-guide.md"}\n'
        '  - {"text": "Second", '
        '"source": "observations/archived/20260615T083000-9a8b7c6d.md"}\n'
        "---\n\nBody.\n",
    )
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
    assert b"# Household finances\r\n" in moved_bytes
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
    assert f'context: "{NEW}"' in question.read_text()
    assert f'target: "{NEW}#budget"' in question.read_text()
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
    assert f"Open questions updated:\n- {OPEN}" in kb.git("log", "-1", "--format=%B")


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


@pytest.mark.parametrize("link", ["#budget", "finances.md#budget"])
def test_remove_ignores_self_links(git_kb: Kb, link: str) -> None:
    article = _write(git_kb, OLD, _page("Finances", f"[Budget]({link})\n\n## Budget\n"))
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", OLD)

    _ok(git_kb, "rm", OLD)

    assert not article.exists()


@pytest.mark.parametrize("move_first", [False, True])
def test_remove_lists_links_and_open_question_contexts(git_kb: Kb, move_first: bool) -> None:
    _write(git_kb, OLD, _page("Finances", "Budget.\n"))
    linking = _write(git_kb, NEARBY, _page("Taxes", "[Finances](finances.md)\n"))
    _write(git_kb, OPEN, '---\ntitle: Open\ncontext: "./user/finances.md"\n---\n')
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", OLD)
    path = OLD
    if move_first:
        _ok(git_kb, "mv", OLD, NEW)
        path = NEW

    refused = git_kb("rm", path)

    assert refused.returncode == 1
    assert f"pages link to {path}" in refused.stderr
    assert NEARBY in refused.stderr
    assert OPEN in refused.stderr
    assert "change the context or resolve" in refused.stderr
    assert (git_kb.content / path).is_file()

    linking.write_text(_page("Taxes", "Budget.\n"), encoding="utf-8")
    _refused(git_kb, ("rm", path), OPEN)


def test_rename_keeps_a_distinct_h1_and_reports_it(git_kb: Kb) -> None:
    text = _page("Finances", "Budget.\n").replace("# Finances", "# Budget and accounts")
    _write(git_kb, OLD, text)
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", OLD)

    report = _ok(git_kb, "mv", OLD, NEW, "--title", "Household finances")

    moved = (git_kb.content / NEW).read_text()
    assert 'title: "Household finances"' in moved
    assert "# Budget and accounts\n" in moved
    assert "H1" in report and "Budget and accounts" in report


def test_move_with_title_rewrites_a_conflict_target_on_the_h1(git_kb: Kb) -> None:
    page = "knowledge/user/old-title.md"
    destination = "knowledge/money/new-title.md"
    question = _write(
        git_kb,
        "questions/open/h1-conflict.md",
        "---\ntitle: Title conflict\ncontext: knowledge/infra\nkind: conflict\n"
        f"target: {page}#old-title\nclaims:\n"
        '  - {"text": "First", "source": "sources/vendor-guide.md"}\n'
        '  - {"text": "Second", "source": "Alex, 2026-10-20"}\n'
        "---\n\nThe titles differ.\n",
    )
    _write(git_kb, page, _page("Old title", "## Status\nCurrent.\n"))
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", page)

    _ok(git_kb, "mv", page, destination, "--title", "New title")
    _ok(git_kb, "curate", "finish")

    assert 'target: "knowledge/money/new-title.md#new-title"' in question.read_text()
    assert (
        git_kb.git("show", "HEAD:questions/open/h1-conflict.md").find(
            'target: "knowledge/money/new-title.md#new-title"'
        )
        >= 0
    )


@pytest.mark.parametrize(
    ("headings", "old_anchor", "new_title", "expected_anchor"),
    [
        pytest.param(
            "# Foo\n\n```md\n## Foo\n```\n\n- Parent\n  - ## Foo\n\n| ## Foo |\n|---|\n\n## Foo\n",
            "foo-1",
            "Bar",
            "foo",
            id="duplicate-h1-h2-with-markdown-neighbors-and-crlf",
        ),
        pytest.param(
            "# Foo\n\n## Bar\n",
            "bar",
            "Bar",
            "bar-1",
            id="renamed-h1-duplicates-following-h2",
        ),
        pytest.param(
            "# Foo\n\n## Bar\n\n## Unaffected e.g. NAS\n",
            "unaffected-eg-nas",
            "Bar",
            "unaffected-eg-nas",
            id="unaffected-heading-keeps-its-anchor",
        ),
    ],
)
def test_move_with_title_preserves_conflict_heading_targets_by_position(
    git_kb: Kb,
    headings: str,
    old_anchor: str,
    new_title: str,
    expected_anchor: str,
) -> None:
    old = "knowledge/user/old.md"
    new = "knowledge/money/new.md"
    article = ("---\ntitle: Foo\nupdated: 2026-10-20\n---\n\n" + headings).replace("\n", "\r\n")
    _write(git_kb, old, article)
    _write(
        git_kb,
        "questions/open/heading-conflict.md",
        "---\ntitle: Heading conflict\ncontext: knowledge/infra\nkind: conflict\n"
        f"target: {old}#{old_anchor}\nclaims:\n"
        '  - {"text": "First", "source": "sources/vendor-guide.md"}\n'
        '  - {"text": "Second", "source": "Alex, 2026-10-20"}\n'
        "---\n\nThe heading remains disputed.\n",
    )
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", old)

    _ok(git_kb, "mv", old, new, "--title", new_title)
    _ok(git_kb, "curate", "finish")

    moved_question = (git_kb.content / "questions/open/heading-conflict.md").read_text(
        encoding="utf-8"
    )
    assert f'target: "{new}#{expected_anchor}"' in moved_question


@pytest.mark.parametrize("command", ["move", "title-only"])
def test_title_change_preserves_links_to_duplicate_headings(git_kb: Kb, command: str) -> None:
    old = "knowledge/device.md"
    new = "knowledge/renamed.md" if command == "move" else old
    _write(
        git_kb,
        old,
        _page("Device", "[Self](#device-2).\n\n## Device\n\nFirst.\n\n## Device\n\nSecond.\n"),
    )
    inbound = _write(
        git_kb,
        "knowledge/manual.md",
        _page(
            "Device manual",
            "[Title](device.md?view=full#device) [First](device.md#device-1) See note.[^second]\n\n"
            "[^second]: [Second](device.md#device-2).\n",
        ),
    )
    question = _write(
        git_kb,
        OPEN,
        f"---\ntitle: Device conflict\ncontext: knowledge/infra\nkind: conflict\ntarget: {old}#device-2\n"
        'claims:\n  - {"text": "First", "source": "Alex, 2026-10-19"}\n'
        '  - {"text": "Second", "source": "Alex, 2026-10-20"}\n'
        "---\n\n[Title](../../knowledge/device.md#device) [First](../../knowledge/device.md#device-1).\n",
    )
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", old)

    if command == "move":
        _ok(git_kb, "mv", old, new, "--title", "Peripheral")
    else:
        _ok(git_kb, "edit", "meta", old, "title", "Peripheral")
    _ok(git_kb, "curate", "finish")

    filename = Path(new).name
    assert "[Self](#device-1)" in (git_kb.content / new).read_text(encoding="utf-8")
    assert f"[Title]({filename}?view=full#peripheral)" in inbound.read_text()
    assert f"[First]({filename}#device)" in inbound.read_text()
    assert f"[^second]: [Second]({filename}#device-1)" in inbound.read_text()
    assert f'target: "{new}#device-1"' in question.read_text()
    assert f"[Title](../../{new}#peripheral) [First](../../{new}#device)" in question.read_text()


@pytest.mark.parametrize("command", ["move", "title-only"])
def test_slugless_title_preserves_h1_and_h2_references(
    git_kb: Kb, tmp_path: Path, command: str
) -> None:
    old = "knowledge/subject.md"
    new = "knowledge/renamed.md" if command == "move" else old
    _write(git_kb, old, _page("Title", "[Lead](#title).\n\n## Title\n\n[Details](#title-1).\n"))
    inbound = _write(
        git_kb,
        "knowledge/manual.md",
        _page(
            "Manual",
            "[Lead](subject.md?view=full#title) [Details](subject.md#title-1).[^note]\n\n"
            "[^note]: [Lead](subject.md#title) [Details](subject.md#title-1).\n",
        ),
    )
    questions = {}
    for name, anchor in (("Lead", "title"), ("Details", "title-1")):
        questions[name] = _write(
            git_kb,
            f"questions/open/{name.lower()}-conflict.md",
            f"---\ntitle: {name} conflict\ncontext: knowledge\nkind: conflict\n"
            f"target: {old}#{anchor}\n"
            'claims:\n  - {"text": "First", "source": "Alex, 2026-10-19"}\n'
            '  - {"text": "Second", "source": "Alex, 2026-10-20"}\n'
            f"---\n\n[{name}](../../{old}#{anchor}).\n",
        )
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", old)

    if command == "move":
        _ok(git_kb, "mv", old, new, "--title", "!!!")
    else:
        _ok(git_kb, "edit", "meta", old, "title", "!!!")
    _ok(git_kb, "curate", "finish")
    _ok(git_kb, "lint", new)

    filename = Path(new).name
    page = (git_kb.content / new).read_text(encoding="utf-8")
    assert f"# !!!\n\n[Lead]({filename})." in page
    assert "## Title\n\n[Details](#title)." in page
    assert f"[Lead]({filename}?view=full) [Details]({filename}#title)." in inbound.read_text()
    assert f"[^note]: [Lead]({filename}) [Details]({filename}#title)." in inbound.read_text()
    for name, target in (("Lead", new), ("Details", f"{new}#title")):
        question = questions[name].read_text(encoding="utf-8")
        assert f'target: "{target}"' in question
        assert f"[{name}](../../{target})." in question

    lead = _ok(git_kb, "read", f"{new}#top")
    details = _ok(git_kb, "read", f"{new}#1")
    assert "Disputed: Lead conflict" in lead
    assert "Disputed: Details conflict" in details

    output = tmp_path / "site"
    _ok(git_kb, "export", str(output))
    rendered = (output / new).read_text(encoding="utf-8")
    assert "# !!!\n> [!warning] Disputed: Lead conflict\n" in rendered
    assert "## Title\n> [!warning] Disputed: Details conflict\n" in rendered
    disputed = (output / "disputed.md").read_text(encoding="utf-8")
    assert f"Target: [{new}]({new})" in disputed
    assert f"Target: [{new}\\#title]({new}#title)" in disputed


def test_title_change_preserves_a_legacy_page_target_when_the_slug_appears(git_kb: Kb) -> None:
    page = "knowledge/subject.md"
    _write(git_kb, page, _page("!!!", "Lead prose.\n").replace("title: !!!", 'title: "!!!"'))
    question = _write(
        git_kb,
        OPEN,
        f"---\ntitle: Lead conflict\ncontext: knowledge\nkind: conflict\ntarget: {page}#title\n"
        'claims:\n  - {"text": "First", "source": "Alex, 2026-10-19"}\n'
        '  - {"text": "Second", "source": "Alex, 2026-10-20"}\n'
        "---\n\nThe claims disagree.\n",
    )
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", page)

    _ok(git_kb, "edit", "meta", page, "title", "Title")
    _ok(git_kb, "curate", "finish")

    assert f'target: "{page}"' in question.read_text(encoding="utf-8")


def test_remove_refuses_a_page_targeted_by_an_open_conflict(git_kb: Kb) -> None:
    page = "knowledge/user/targeted.md"
    _write(git_kb, page, _page("Targeted", "Status.\n"))
    question = _write(
        git_kb,
        "questions/open/target-conflict.md",
        "---\ntitle: Target conflict\ncontext: knowledge/infra\nkind: conflict\n"
        f"target: {page}#targeted\nclaims:\n"
        '  - {"text": "First", "source": "sources/vendor-guide.md"}\n'
        '  - {"text": "Second", "source": "Alex, 2026-10-20"}\n'
        "---\n\nTwo sources disagree.\n",
    )
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", page)

    refused = git_kb("rm", page)

    assert refused.returncode == 1
    assert refused.stderr.splitlines() == [
        f"rm: open questions target {page}:",
        "  questions/open/target-conflict.md",
        "First change each target or resolve the question.",
    ]
    assert question.is_file()
    assert (git_kb.content / page).is_file()


def test_move_rewrites_question_body_with_an_unrelated_context(git_kb: Kb) -> None:
    _write(git_kb, OLD, _page("Finances", "## Budget\n"))
    original = (
        '---\ntitle: Open\ncontext: "knowledge/infra"\n---\n\n'
        f"[Budget][report] `[example](../../{OLD})`\n\n"
        f'[report]: ../../{OLD}#budget "Report"\n'
    )
    question = _write(git_kb, OPEN, original)
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", OLD)

    _ok(git_kb, "mv", OLD, NEW)
    _ok(git_kb, "curate", "finish")

    expected = original.replace(f"[report]: ../../{OLD}", f"[report]: ../../{NEW}")
    assert question.read_text() == expected
    assert git_kb.git("show", f"HEAD:{OPEN}") == expected


def test_move_preserves_query_and_fragment_text(git_kb: Kb) -> None:
    target = "knowledge/money/reports/finances.md"
    query = "?view=full&tag=%2f"
    _write(
        git_kb,
        OLD,
        _page("Finances", f"[Taxes](taxes.md{query}#summary) [Again]({query}#budget)\n"),
    )
    _write(git_kb, NEARBY, _page("Taxes", "## Summary\n"))
    inbound = _write(git_kb, INBOUND, _page("Budget", f"[Page](../user/finances.md{query})\n"))
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", OLD)

    _ok(git_kb, "mv", OLD, target)

    moved = (git_kb.content / target).read_text()
    assert f"[Taxes](../../user/taxes.md{query}#summary) [Again]({query}#budget)" in moved
    assert f"[Page](../money/reports/finances.md{query})" in inbound.read_text()


def test_chained_moves_list_only_endpoints_in_commit_page_scope(git_kb: Kb) -> None:
    final = "knowledge/money/accounts.md"
    _write(git_kb, OLD, _page("Finances", "Budget.\n"))
    _seed(git_kb)
    _ok(git_kb, "curate", "start", "--pages", OLD)

    _ok(git_kb, "mv", OLD, NEW)
    _ok(git_kb, "mv", NEW, final)
    _ok(git_kb, "curate", "finish")

    message = git_kb.git("log", "-1", "--format=%B")
    assert message.split("Page scope:\n")[1].split("\n\n")[0].splitlines() == [
        f"- {OLD}",
        f"- {final}",
    ]
