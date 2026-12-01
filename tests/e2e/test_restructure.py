"""Extract and merge pages inside isolated curation batches."""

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


def _ok(kb: Kb, *words: str) -> str:
    result = kb(*words)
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
        "## Rollout\n\nMoved prose[^private]. [Another][index].\n\n"
        "### Detailed steps\n\nStep uses [the next section](#aftercare).\n\n"
        "## Aftercare\n\n[Child](#detailed-steps).\n\n"
        '[index]: <index.md> "Wiki index"\n\n'
        "[^private]: See [index](index.md) and the shared note[^shared].\n\n"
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
    assert '[another](<index.md> "Wiki index")' in source
    assert "[Child](team/details.md#detailed-steps)" in source
    assert "## Rollout" in new and "### Detailed steps" in new and "## Related" in new
    assert "[the next section](../operations.md#aftercare)" in new
    assert '[Another](<../index.md> "Wiki index")' in new
    assert "[^private]: See [index](../index.md) and the shared note[^shared]." in new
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


def test_extract_subsection_warns_about_the_default_summary(git_kb: Kb) -> None:
    kb = git_kb
    _page(kb, INDEX, "Wiki", "")
    _page(
        kb,
        SOURCE,
        "Operations",
        "[Home][reference] [there](#child).\n\n"
        "## Parent\n\n### Child\n\n#### Detail\n\nText.\n\n"
        "[reference]: index.md\n",
    )
    _start(kb, SOURCE)
    _ok(kb, "edit", "extract", f"{SOURCE}#01.01", "--to", DESTINATION, "--title", "Entity")

    new = (kb.content / DESTINATION).read_text(encoding="utf-8")
    assert "# Entity\n" in new and "## Child\n" in new and "### Detail\n" in new
    assert "[Home](<index.md>) [there](team/details.md)." in (kb.content / SOURCE).read_text()
    assert "warning: unfinished extracted section summary" in _ok(kb, "lint", SOURCE)
    assert "warning: unfinished extracted section summary" in _ok(kb, "curate", "finish")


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
        "## Related\n\n[Old](../operations.md#child).\n\n"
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
    question.write_text(question.read_text().replace("context: infra", f"context: {SOURCE}"))
    base = _start(kb, SOURCE, DESTINATION)

    _ok(kb, "edit", "merge", SOURCE, DESTINATION, "--under", "Summary")

    merged = (kb.content / DESTINATION).read_text(encoding="utf-8")
    assert not (kb.content / SOURCE).exists()
    assert 'aliases:\n  - "Existing alias"\n  - "Operations"\n  - "Old operations"\n' in merged
    assert "### Operations\n\nSource lead[^shared-3]." in merged
    assert "### Summary\n\n#### Child\n\nMoved[^shared-3]. `[^shared]`" in merged
    assert "[^shared]: Destination note[^shared-2]." in merged
    assert "[^shared-3]: Source note, see [index](../index.md)." in merged
    assert "[Home](<../index.md>)" in merged
    assert "[ref]: ../index.md#start" in merged
    assert "[Old](#child)" in merged
    index = (kb.content / INDEX).read_text(encoding="utf-8")
    assert "[Old](team/details.md?view=full#summary-1)" in index
    assert "[Page](team/details.md) [Top](team/details.md)" in index
    assert f'context: "{DESTINATION}"' in question.read_text()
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
