"""Extract and merge pages inside isolated curation batches."""

import pytest

from .harness import Kb

SOURCE = "knowledge/operations.md"
DESTINATION = "knowledge/team/details.md"
INDEX = "knowledge/index.md"
QUESTION = "questions/open/20261001T090000-bbbb2222.md"


def _write(kb: Kb, path: str, text: str) -> None:
    target = kb.content / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _page(kb: Kb, path: str, title: str, body: str, *, aliases: str = "") -> None:
    _write(
        kb, path, f"---\ntitle: {title}\nupdated: 2026-10-20\n{aliases}---\n\n# {title}\n\n{body}"
    )


def _ok(kb: Kb, *words: str, stdin: str | None = None) -> str:
    result = kb(*words, stdin=stdin)
    assert result.returncode == 0, result.stderr
    return result.stdout


def _start(kb: Kb, *pages: str) -> str:
    kb.git("add", "--all")
    kb.git("commit", "-qm", "Prepare wiki pages")
    base = kb.git("rev-parse", "HEAD")
    _ok(kb, "curate", "start", "--pages", *pages)
    return base


def test_extract_keeps_shared_and_nested_footnotes_and_rewrites_links(git_kb: Kb) -> None:
    kb = git_kb
    _page(
        kb,
        SOURCE,
        "Operations",
        "Lead with a note[^shared] and [another][index].\n\n"
        "## Rollout\n\nMoved prose[^private]. [Another][index]. [Back](#rollout).\n\n"
        "### Detailed steps\n\nStep uses [the next section](#aftercare).\n\n"
        '[index]: <index.md> "Wiki index"\n\n'
        "## Aftercare\n\n[Child](#detailed-steps).\n\n"
        "[^private]: See [the index][index] and the shared note[^shared].\n\n"
        "[^shared]: Alex, 2026-01-01\n",
    )
    _page(
        kb,
        INDEX,
        "Wiki",
        "[Rollout][rollout] and [steps](operations.md#detailed-steps).\n\n"
        "[rollout]: operations.md#rollout\n",
    )
    base = _start(kb, SOURCE)
    _ok(kb, "edit", "extract", f"{SOURCE}#rollout", "--to", DESTINATION, "--summary", "Summary.")

    source = (kb.content / SOURCE).read_text(encoding="utf-8")
    new = (kb.content / DESTINATION).read_text(encoding="utf-8")
    index = (kb.content / INDEX).read_text(encoding="utf-8")
    assert "## Rollout\n\nSummary.\n\n[Read more](team/details.md)" in source
    assert "[^private]" not in source
    assert "[^shared]: Alex, 2026-01-01" in source
    assert "[another][index]" in source
    assert '[index]: <index.md> "Wiki index"' in source
    assert "[Child](team/details.md#detailed-steps)" in source
    assert "# Rollout\n" in new and "## Rollout" not in new
    assert "\n## Detailed steps\n" in new and "\n## Related\n" in new
    assert "[Back](#rollout)" in new
    assert "[the next section](../operations.md#aftercare)" in new
    assert '[Another](<../index.md> "Wiki index")' in new
    assert (
        '[^private]: See [the index](<../index.md> "Wiki index") and the shared note[^shared].'
        in new
    )
    assert "[^shared]: Alex, 2026-01-01" in new
    assert "[rollout]: team/details.md\n" in index
    assert "(team/details.md#detailed-steps)" in index
    findings = _ok(kb, "lint", SOURCE, DESTINATION, INDEX)
    assert not any(
        line.startswith((f"{SOURCE}:", f"{DESTINATION}:", f"{INDEX}:"))
        for line in findings.splitlines()
    )

    assert kb.git("rev-parse", "HEAD") == base
    assert kb.git("diff", "--cached", "--name-only") == ""
    _ok(kb, "curate", "finish")
    assert kb.git("rev-parse", "HEAD^") == base
    assert kb.git("status", "--porcelain") == ""


@pytest.mark.parametrize("command", ["extract", "merge"])
def test_restructure_preserves_duplicate_heading_links_in_pages_and_questions(
    git_kb: Kb, command: str
) -> None:
    kb = git_kb
    named_pages: tuple[str, ...]
    words: tuple[str, ...]
    if command == "extract":
        _page(
            kb,
            SOURCE,
            "Operations",
            "## Segment\n\n### Repeat\n\nMoved.\n\n## Later\n\n### Repeat\n\nStayed.\n",
        )
        original_first = "operations.md#repeat"
        original_second = "operations.md#repeat-1"
        mapped_first = "team/details.md#repeat-1"
        mapped_second = "operations.md#repeat"
        named_pages = (SOURCE,)
        words = (
            "extract",
            f"{SOURCE}#segment",
            "--to",
            DESTINATION,
            "--title",
            "Repeat",
            "--summary",
            "Summary.",
        )
    else:
        _page(kb, SOURCE, "Operations", "## Repeat\n\nFirst.\n\n## Repeat\n\nSecond.\n")
        _page(kb, DESTINATION, "Details", "## Spot\n\nHere.\n\n## Repeat\n\nStayed.\n")
        original_first = "operations.md#repeat-1"
        original_second = "team/details.md#repeat"
        mapped_first = "team/details.md#repeat-1"
        mapped_second = "team/details.md#repeat-2"
        named_pages = (SOURCE, DESTINATION)
        words = ("merge", SOURCE, DESTINATION, "--under", "spot")
    _page(
        kb,
        INDEX,
        "Wiki",
        f"[First]({original_first}).[^second]\n\n[^second]: [Second]({original_second}).\n",
    )
    _write(
        kb,
        QUESTION,
        "---\ntitle: Repeat conflict\ncontext: knowledge\nkind: conflict\n"
        f"target: knowledge/{original_second}\nclaims:\n"
        '  - {"text": "First", "source": "Alex, 2026-10-19"}\n'
        '  - {"text": "Second", "source": "Alex, 2026-10-20"}\n'
        f"---\n\n[First](../../knowledge/{original_first}) [Second](../../knowledge/{original_second}).\n",
    )
    _start(kb, *named_pages)

    _ok(kb, "edit", *words)
    _ok(kb, "curate", "finish")

    index = (kb.content / INDEX).read_text(encoding="utf-8")
    assert f"[First]({mapped_first})" in index
    assert f"[^second]: [Second]({mapped_second})" in index
    question = (kb.content / QUESTION).read_text(encoding="utf-8")
    assert f'target: "knowledge/{mapped_second}"' in question
    assert f"[First](../../knowledge/{mapped_first})" in question
    assert f"[Second](../../knowledge/{mapped_second})" in question


def test_extract_with_slugless_title_retargets_links_and_conflict_to_new_page(git_kb: Kb) -> None:
    kb = git_kb
    _page(
        kb,
        SOURCE,
        "Operations",
        "## Operations\n\nMoved prose. [Self](#operations-1).\n",
    )
    _page(
        kb,
        INDEX,
        "Wiki",
        "[Section](operations.md#operations-1).[^section]\n\n"
        "[^section]: [Section](operations.md#operations-1).\n",
    )
    _write(
        kb,
        QUESTION,
        "---\ntitle: Operations conflict\ncontext: knowledge\nkind: conflict\n"
        f"target: {SOURCE}#operations-1\nclaims:\n"
        '  - {"text": "First", "source": "Alex, 2026-10-19"}\n'
        '  - {"text": "Second", "source": "Alex, 2026-10-20"}\n'
        f"---\n\n[Section](../../{SOURCE}#operations-1).\n",
    )
    _start(kb, SOURCE)

    _ok(
        kb,
        "edit",
        "extract",
        f"{SOURCE}#1",
        "--to",
        DESTINATION,
        "--title",
        "!!!",
        "--summary",
        "Summary.",
    )
    _ok(kb, "curate", "finish")

    source = (kb.content / SOURCE).read_text(encoding="utf-8")
    assert "## Operations\n\nSummary." in source
    extracted = (kb.content / DESTINATION).read_text(encoding="utf-8")
    assert "# !!!\n" in extracted
    assert "Moved prose. [Self](details.md)." in extracted
    index = (kb.content / INDEX).read_text(encoding="utf-8")
    assert "[Section](team/details.md).[^section]" in index
    assert "[^section]: [Section](team/details.md)." in index
    question = (kb.content / QUESTION).read_text(encoding="utf-8")
    assert f'target: "{DESTINATION}"' in question
    assert f"[Section](../../{DESTINATION})." in question


def test_extract_subsection_blocks_on_the_default_summary(git_kb: Kb) -> None:
    kb = git_kb
    _page(kb, INDEX, "Wiki", "")
    _page(
        kb,
        SOURCE,
        "Operations",
        "[Home][reference] [there](#child).\n\n"
        "## Parent\n\n<!-- kb-section: verified=2026-10-20 -->\n\n"
        "### Child\n\n#### Detail\n\nText.\n\n"
        "[reference]: index.md",
    )
    _start(kb, SOURCE)
    extracted = _ok(
        kb, "edit", "extract", f"{SOURCE}#01.01", "--to", DESTINATION, "--title", "Entity"
    )
    assert "Warning: unfinished extracted section summary. Replace it before publishing." in (
        extracted
    )

    new = (kb.content / DESTINATION).read_text(encoding="utf-8")
    assert "# Entity\n" in new and "## Child\n" not in new and "\n## Detail\n" in new
    assert "[Home][reference] [there](team/details.md)." in (kb.content / SOURCE).read_text()
    lint_result = kb("lint", SOURCE)
    assert lint_result.returncode == 1
    assert "error: unfinished extracted section summary" in lint_result.stdout
    finish = kb("curate", "finish")
    assert finish.returncode == 1
    assert "error: unfinished extracted section summary" in finish.stderr


def test_merge_nests_sections_preserves_colliding_notes_and_commits_question_context(
    git_kb: Kb,
) -> None:
    kb = git_kb
    _page(
        kb,
        SOURCE,
        "Operations",
        "Source lead[^shared].\n\n## Summary\n\n### Child\n\n"
        "Moved[^SHARED]. `[^shared]` [Home][ref].\n\n"
        "[ref]: index.md\n\n"
        "[^shared]: Source note, see [index](index.md).\n",
        aliases="aliases:\n  - Old operations\n  - Existing alias\n",
    )
    _page(
        kb,
        DESTINATION,
        "Details",
        "## Summary\n\nFirst[^shared] and [a link][ref].\n\n"
        "## Related\n\n[Old](../operations.md#child) and [Page](../operations.md).\n\n"
        "[ref]: ../index.md#start\n\n"
        "[^shared]: Destination note[^shared-2].\n\n"
        "[^shared-2]: Alex, 2026-01-02\n",
        aliases="aliases:\n  - Existing alias\n",
    )
    _page(
        kb,
        INDEX,
        "Wiki",
        "## Start\n\n[Old](operations.md?view=full#summary) "
        "[Page](operations.md) [Top](operations.md#top).\n",
    )
    question = kb.content / QUESTION
    question_text = question.read_text().replace("context: infra", f"context: {SOURCE}")
    question_text = question_text.replace(
        "source: curator\n",
        "source: curator\n"
        "kind: conflict\n"
        f'target: "{SOURCE}#summary"\n'
        "claims:\n"
        '  - {"text": "First value", "source": "sources/vendor-guide.md#1"}\n'
        '  - {"text": "Second value", '
        '"source": "observations/archived/20260615T083000-9a8b7c6d.md"}\n',
    )
    question.write_text(question_text)
    lead_question = "questions/open/lead-conflict.md"
    _write(
        kb,
        lead_question,
        question_text.replace(f'{SOURCE}#summary"', f'{SOURCE}"'),
    )
    base = _start(kb, SOURCE, DESTINATION)

    _ok(kb, "edit", "merge", SOURCE, DESTINATION, "--under", "Summary")

    merged = (kb.content / DESTINATION).read_text(encoding="utf-8")
    assert not (kb.content / SOURCE).exists()
    assert 'aliases:\n  - "Existing alias"\n  - "Operations"\n  - "Old operations"\n' in merged
    assert "### Operations\n\nSource lead[^shared-3]." in merged
    assert "#### Summary\n\n##### Child\n\nMoved[^shared-3]. `[^shared]`" in merged
    assert "[^shared]: Destination note[^shared-2]." in merged
    assert "[^shared-3]: Source note, see [index](../index.md)." in merged
    assert "[Home](<../index.md>)" in merged
    assert "[ref]: ../index.md#start" in merged
    assert "[Old](#child) and [Page](#operations)" in merged
    index = (kb.content / INDEX).read_text(encoding="utf-8")
    assert "[Old](team/details.md?view=full#summary-1)" in index
    assert "[Page](team/details.md#operations) [Top](team/details.md#operations)" in index
    assert f'context: "{DESTINATION}"' in question.read_text()
    assert f'target: "{DESTINATION}#summary-1"' in question.read_text()
    assert f'target: "{DESTINATION}#operations"' in (kb.content / lead_question).read_text(
        encoding="utf-8"
    )
    assert kb.git("rev-parse", "HEAD") == base
    assert "0 errors" in _ok(kb, "lint", DESTINATION, INDEX)
    _ok(kb, "curate", "finish")
    assert kb.git("rev-parse", "HEAD^") == base
    assert kb.git("status", "--porcelain") == ""


def test_merge_appends_before_related_and_validates_arguments(git_kb: Kb) -> None:
    kb = git_kb
    _page(kb, SOURCE, "Operations", "## Moved\n\nText.\n")
    _page(kb, DESTINATION, "Details", "## First\n\nText.\n\n## Related\n")
    failure = kb("edit", "merge", SOURCE, DESTINATION)
    assert failure.returncode == 1 and "start a batch" in failure.stderr
    _start(kb, SOURCE, DESTINATION)
    same = kb("edit", "merge", SOURCE, SOURCE)
    assert same.returncode == 1 and "two distinct pages" in same.stderr
    missing = kb("edit", "merge", SOURCE, DESTINATION, "--under", "Missing")
    assert missing.returncode == 1 and "no section" in missing.stderr
    _ok(kb, "edit", "merge", SOURCE, DESTINATION)
    headings = (kb.content / DESTINATION).read_text().splitlines()
    assert [line for line in headings if line.startswith("## ")] == [
        "## First",
        "## Moved",
        "## Related",
    ]


@pytest.mark.parametrize("action", ["extract", "merge"])
@pytest.mark.parametrize("source_field", ["front matter", "section marker", "parent marker"])
def test_restructure_requires_converting_legacy_sources(
    git_kb: Kb, action: str, source_field: str
) -> None:
    kb = git_kb
    front = "sources:\n  - receipt.md\n" if source_field == "front matter" else ""
    marker = "<!-- kb-section: sources=receipt.md -->\n\n"
    parent = marker if source_field == "parent marker" else ""
    child = marker if source_field == "section marker" else ""
    _page(
        kb, SOURCE, "Operations", f"## Parent\n\n{parent}### Moved\n\n{child}Text.\n", aliases=front
    )
    words: tuple[str, ...]
    pages: tuple[str, ...]
    if action == "merge":
        _page(kb, DESTINATION, "Details", "Lead.\n")
        words = ("edit", "merge", SOURCE, DESTINATION)
        pages = (SOURCE, DESTINATION)
    else:
        words = ("edit", "extract", f"{SOURCE}#moved", "--to", DESTINATION)
        pages = (SOURCE,)
    _start(kb, *pages)
    assert f"deprecated: {'front matter sources' if front else 'section marker'}" in _ok(
        kb, "lint", SOURCE
    )
    before = kb.git("status", "--porcelain")

    result = kb(*words)

    assert result.returncode == 1
    assert "convert legacy sources to footnotes first" in result.stderr
    assert kb.git("status", "--porcelain") == before


def test_merge_preserves_missing_anchor_and_falls_back_for_discarded_h1(git_kb: Kb) -> None:
    kb = git_kb
    _page(kb, SOURCE, "Operations", "## Moved\n\nText.\n")
    _page(kb, DESTINATION, "Details", "Lead.\n")
    _page(
        kb,
        INDEX,
        "Wiki",
        "[Missing](operations.md?view=full#gone) [Old H1](operations.md#operations).\n",
    )
    _start(kb, SOURCE, DESTINATION)

    _ok(kb, "edit", "merge", SOURCE, DESTINATION)

    index = (kb.content / INDEX).read_text(encoding="utf-8")
    assert "[Missing](team/details.md?view=full#gone) [Old H1](team/details.md)" in index
    result = kb("lint", INDEX)
    assert result.returncode == 1
    assert "missing local Markdown link anchor '#gone'" in result.stdout


def test_merge_refuses_to_nest_below_h6(git_kb: Kb) -> None:
    kb = git_kb
    _page(kb, SOURCE, "Operations", "Lead.\n\n## Moved\n\n###### Deep\n\nText.\n")
    _page(kb, DESTINATION, "Details", "Lead.\n")
    _start(kb, SOURCE, DESTINATION)
    before = kb.git("status", "--porcelain")

    result = kb("edit", "merge", SOURCE, DESTINATION)

    assert result.returncode == 1
    assert "cannot nest heading 'Deep' below H6" in result.stderr
    assert kb.git("status", "--porcelain") == before


def test_extract_preserves_crlf_and_rebases_assets_and_local_root_links(git_kb: Kb) -> None:
    kb = git_kb
    _page(
        kb,
        SOURCE,
        "Operations",
        "Lead.\n\n## Moved\n\n[Back](#moved) ![Diagram](images/flow.png) "
        "[Data](data.csv?download=1#row) [Self][ref].[^one][^two]\n\n"
        "[ref]: operations.md#moved\n\n[^one]: First.\n\n[^two]: Second.\n",
    )
    _write(kb, "knowledge/images/flow.png", "fixture")
    _write(kb, "knowledge/data.csv", "value\n")
    source = kb.content / SOURCE
    source.write_bytes(source.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    _start(kb, SOURCE)

    _ok(
        kb,
        "edit",
        "extract",
        f"{SOURCE}#moved",
        "--to",
        DESTINATION,
        "--title",
        "New Title",
        "--summary",
        "Summary.\r\n\r\nMore.",
    )

    new = (kb.content / DESTINATION).read_bytes()
    assert b"\n" not in source.read_bytes().replace(b"\r\n", b"")
    assert b"\n" not in new.replace(b"\r\n", b"")
    assert b"Summary.\r\n\r\nMore." in source.read_bytes()
    assert b"[Back](#new-title)" in new
    assert b"![Diagram](../images/flow.png)" in new
    assert b"[Data](../data.csv?download=1#row)" in new
    assert b"[Self](<#new-title>)" in new
    assert b"[^one]: First.\r\n\r\n[^two]: Second.\r\n" in new


def test_extract_lists_open_questions_with_the_source_context(git_kb: Kb) -> None:
    kb = git_kb
    _page(kb, SOURCE, "Operations", "## Moved\n\nText.\n")
    question = kb.content / QUESTION
    question.write_text(question.read_text().replace("context: infra", "context: operations.md"))
    original = question.read_bytes()
    _start(kb, SOURCE)

    report = _ok(kb, "edit", "extract", f"{SOURCE}#moved", "--to", DESTINATION)

    assert f"Open questions with context {SOURCE}:\n  {QUESTION}" in report
    assert question.read_bytes() == original


def test_extract_rewrites_conflict_targets_for_moved_headings(git_kb: Kb) -> None:
    kb = git_kb
    _page(kb, SOURCE, "Operations", "## Moved\n\nText.\n\n### Child\n\nMore.\n")
    question = kb.content / QUESTION
    question_text = question.read_text().replace("context: infra", f"context: {SOURCE}")
    question_text = question_text.replace(
        "source: curator\n",
        "source: curator\n"
        "kind: conflict\n"
        f'target: "{SOURCE}#moved"\n'
        "claims:\n"
        '  - {"text": "First value", "source": "sources/vendor-guide.md#1"}\n'
        '  - {"text": "Second value", '
        '"source": "observations/archived/20260615T083000-9a8b7c6d.md"}\n',
    )
    question.write_text(question_text)
    _start(kb, SOURCE)

    _ok(
        kb,
        "edit",
        "extract",
        f"{SOURCE}#moved",
        "--to",
        DESTINATION,
        "--title",
        "Moved details",
        "--summary",
        "Summary.",
    )

    updated = question.read_text()
    assert f'target: "{DESTINATION}#moved-details"' in updated
    assert f"context: {SOURCE}" in updated
    linted = kb("lint", SOURCE, DESTINATION)
    assert linted.returncode == 0, linted.stdout + linted.stderr
    _ok(kb, "curate", "finish")


def test_finish_reports_orphans_only_for_changed_pages(git_kb: Kb) -> None:
    kb = git_kb
    touched = "knowledge/touched.md"
    untouched = "knowledge/untouched.md"
    _page(kb, INDEX, "Wiki", "[Operations](operations.md).\n")
    _page(kb, SOURCE, "Operations", "Lead.\n")
    _page(kb, touched, "Touched", "Lead.\n")
    _page(kb, untouched, "Untouched", "Lead.\n")
    _start(kb, INDEX, touched)
    _ok(kb, "edit", "replace", f"{INDEX}#top", stdin="Links removed.\n")
    _ok(kb, "edit", "append", f"{touched}#top", stdin="Another paragraph.\n")

    finished = _ok(kb, "curate", "finish")

    assert f"{SOURCE}:1: warning: V3:" not in finished
    assert f"{touched}:1: warning: V3:" in finished
    assert f"{untouched}:1: warning: V3:" not in finished
    assert "in unchanged articles:" not in finished
