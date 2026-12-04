"""Page creation and metadata edits in isolated Git repositories."""

import json
from collections.abc import Sequence

import pytest

from .harness import TODAY, Kb

PAGE = "knowledge/a.md"
NEW_PAGE = "knowledge/projects/b.md"
OTHER = "knowledge/c.md"
QUESTION = "questions/open/20261001T090000-bbbb2222.md"
ARTICLE = (
    "---\r\ntitle: A\r\nupdated: 2026-10-20\r\n"
    "ttl: domain\r\nverified: 2026-10-20\r\n"
    "sources:\r\n  - sources/old.md\r\n\r\n  - sources/older.md\r\n"
    "conflict: unresolved\r\n---\r\n\r\n# A\r\n\r\nA lead.\r\n"
)


def _prepare(kb: Kb) -> None:
    (kb.content / PAGE).write_bytes(b"\xef\xbb\xbf" + ARTICLE.encode())
    (kb.content / OTHER).write_text(
        "---\ntitle: Other Page\naliases:\n  - Other Alias\nupdated: 2026-10-20\n---\n# C\n",
        encoding="utf-8",
    )
    kb.git("add", "--", PAGE, OTHER)
    kb.git("commit", "-qm", "Prepare pages")


def _start(kb: Kb, *options: str) -> str:
    result = kb("curate", "start", "--pages", PAGE, *options)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[0].removeprefix("Created batch: ")


def _ok(kb: Kb, *words: str, stdin: str | None = None) -> str:
    result = kb(*words, stdin=stdin)
    assert result.returncode == 0, result.stderr
    return result.stdout


def _refused(kb: Kb, words: Sequence[str], message: str, *, stdin: str | None = None) -> None:
    result = kb(*words, stdin=stdin)
    assert result.returncode == 1
    assert message in result.stderr


@pytest.mark.parametrize("first_page", ["observation-batch", "manual-page"])
def test_first_page_can_be_created_without_an_existing_page(git_kb: Kb, first_page: str) -> None:
    kb = git_kb
    kb.git("rm", "-qr", "knowledge")
    kb.git("commit", "-qm", "Start with no knowledge pages")
    article = kb.content / PAGE
    if first_page == "observation-batch":
        observation = kb.content / "observations/pending/request.md"
        observation.parent.mkdir(parents=True, exist_ok=True)
        observation.write_text(
            "---\ntitle: First page\ncreated: 2026-10-20\n---\n\nDocument the first fact.\n",
            encoding="utf-8",
        )
        kb.git("add", "observations/pending/request.md")
        kb.git("commit", "-qm", "Record request for the first page")
        started = _ok(kb, "curate", "start", "--no-sync", "--observation", "request")
        run = next(
            line.removeprefix("Created batch: ")
            for line in started.splitlines()
            if line.startswith("Created batch: ")
        )
        _ok(kb, "new", PAGE, "--template", "page", "--title", "First page")
        _ok(kb, "edit", "replace", f"{PAGE}#top", stdin="The first curated fact.\n")
        _ok(
            kb,
            "curate",
            "complete",
            run,
            "request.md",
            "--disposition",
            "incorporated",
            f"{PAGE}#first-page",
        )
    else:
        article.parent.mkdir(parents=True, exist_ok=True)
        article.write_text(
            "---\ntitle: First page\nupdated: 2026-10-20\n---\n\n# First page\n",
            encoding="utf-8",
        )
        kb.git("add", PAGE)
        kb.git("commit", "-qm", "Create the first page")
        _start(kb)
        _ok(kb, "edit", "replace", f"{PAGE}#top", stdin="The first curated fact.\n")

    _ok(kb, "curate", "finish", "--no-push")

    assert "The first curated fact." in kb.git("show", f"HEAD:{PAGE}")


def test_page_batch_commits_a_new_page_and_metadata_change_once(git_kb: Kb) -> None:
    kb = git_kb
    _prepare(kb)
    before = kb.git("rev-parse", "HEAD")
    run = _start(kb, "--title", "Migrate pages")
    manifest = f"observations/batches/{run}.json"
    batch = json.loads((kb.content / manifest).read_text(encoding="utf-8"))
    assert batch["kind"] == "pages"
    assert batch["schema_version"] == 4
    assert batch["pages"] == [PAGE]
    assert batch["title"] == "Migrate pages"
    assert batch["members"] == []
    assert f"Page batch: Migrate pages\n  {PAGE}" in _ok(kb, "curate", "status", run)
    assert "No observations in this batch." in _ok(kb, "curate", "next", run)

    new_output = _ok(
        kb,
        "new",
        NEW_PAGE,
        "--template",
        "project",
        "--title",
        "B",
        "--alias",
        "Bee",
        "--alias=Project B",
    )
    assert "Warning: unfinished page template placeholder. Replace the lead before publishing." in (
        new_output
    )
    _ok(kb, "edit", "meta", PAGE, "ttl", "--unset")

    assert kb.git("rev-parse", "HEAD") == before
    assert kb.git("diff", "--cached", "--name-only") == ""
    lint_result = kb("lint", NEW_PAGE)
    assert lint_result.returncode == 1
    assert "error: unfinished page template placeholder" in lint_result.stdout
    _refused(kb, ("curate", "finish"), "error: unfinished page template placeholder")
    assert kb.git("rev-parse", "HEAD") == before
    assert kb.git("diff", "--cached", "--name-only") == ""
    assert (kb.content / manifest).is_file()
    _ok(kb, "edit", "replace", f"{NEW_PAGE}#top", stdin="This is the lead.\n")
    result = _ok(kb, "curate", "finish")
    assert "Published locally; no origin configured" in result

    assert kb.git("rev-parse", "HEAD^") == before
    assert kb.git("status", "--porcelain") == ""
    assert set(kb.git("show", "--format=", "--name-only", "HEAD").splitlines()) == {
        PAGE,
        NEW_PAGE,
        manifest,
    }
    assert "ttl:" not in kb.git("show", f"HEAD:{PAGE}")
    page = kb.git("show", f"HEAD:{NEW_PAGE}")
    assert "# B\n" in page
    assert f"updated: {TODAY}\n" in page
    assert 'aliases:\n  - "Bee"\n  - "Project B"\n' in page
    assert [line for line in page.splitlines() if line.startswith("## ")] == [
        "## Status",
        "## Open items",
        "## Decisions",
        "## History",
        "## Related",
    ]
    message = kb.git("log", "-1", "--format=%B")
    assert f"Curate {run}: page batch (Migrate pages)" in message
    assert f"Page scope:\n- {PAGE}" in message
    assert f"- {NEW_PAGE} (added)" in message
    _ok(kb, "curate", "finish", run)
    assert kb.git("rev-parse", "HEAD^") == before


@pytest.mark.parametrize("start_mode", ["pages", "stale"])
@pytest.mark.parametrize("action", ["mv", "rm"])
def test_page_batch_status_and_next_report_pages_moved_or_removed_during_and_after_publish(
    git_kb: Kb, action: str, start_mode: str
) -> None:
    kb = git_kb
    _prepare(kb)
    if start_mode == "pages":
        run = _start(kb)
    else:
        (kb.content / PAGE).write_text(
            "---\ntitle: A\nupdated: 2026-10-20\n---\n\n# A\n\n"
            "## Status\n\nCurrent as of 2020-01-01.[^checked]\n\n"
            "[^checked]: Alex, 2026-10-26\n",
            encoding="utf-8",
        )
        kb.git("add", "--", PAGE)
        kb.git("commit", "-q", "-m", "Prepare stale page fixture", "--", PAGE)
        started = _ok(kb, "curate", "start", "--stale", "1")
        run = started.splitlines()[0].removeprefix("Created batch: ")

    if action == "mv":
        moved = _ok(kb, "mv", PAGE, "knowledge/moved.md")
        assert f"Moved: {PAGE} -> knowledge/moved.md" in moved
    else:
        removed = _ok(kb, "rm", PAGE)
        assert f"Removed: {PAGE}" in removed

    for command in ("status", "next"):
        report = _ok(kb, "curate", command, run)
        assert f"  {PAGE}\n    No longer present (moved or removed)" in report

    finished = _ok(kb, "curate", "finish", run, "--no-push")
    assert "Published locally; no origin configured" in finished

    for command in ("status", "next"):
        report = _ok(kb, "curate", command, run)
        assert f"  {PAGE}\n    No longer present (moved or removed)" in report


def test_meta_edits_keep_title_and_h1_in_sync_and_preserve_bom_and_crlf(git_kb: Kb) -> None:
    kb = git_kb
    _prepare(kb)
    _start(kb)
    _ok(kb, "edit", "meta", "a.md", "title", 'New: "A" #')
    _ok(kb, "edit", "meta", PAGE, "aliases", "Alpha", 'A "quote" \\ slash')
    _ok(kb, "edit", "meta", PAGE, "aliases", "--add", " A Second Name ")
    _ok(kb, "edit", "meta", PAGE, "aliases", "--remove", "a  second name")
    for key in ("ttl", "verified", "sources"):
        _ok(kb, "edit", "meta", PAGE, key, "--unset")
    _ok(kb, "edit", "meta", PAGE, "sources", "--unset")

    text = (kb.content / PAGE).read_bytes()
    assert (
        text
        == (
            '\ufeff---\r\ntitle: "New: \\"A\\" #"\r\nupdated: 2026-10-20\r\n\r\n'
            "conflict: unresolved\r\n"
            'aliases:\r\n  - "Alpha"\r\n  - "A \\"quote\\" \\\\ slash"\r\n'
            '---\r\n\r\n# New: "A" # #\r\n\r\nA lead.\r\n'
        ).encode()
    )
    lint_result = _ok(kb, "lint", PAGE)
    assert "warning: deprecated: front matter conflict" in lint_result
    assert "front-matter title differs from H1" not in lint_result
    _ok(kb, "edit", "meta", PAGE, "conflict", "--unset")
    assert "conflict:" not in (kb.content / PAGE).read_text(encoding="utf-8").split("---", 2)[1]
    _ok(kb, "edit", "meta", PAGE, "aliases", "--remove", "alpha")
    _ok(kb, "edit", "meta", PAGE, "aliases", "--remove", 'A "quote" \\ slash')
    assert b"aliases:" not in (kb.content / PAGE).read_bytes()


@pytest.mark.parametrize(
    "field", ["ttl", "verified", "sources", "conflict", "kind", "private", "recheck"]
)
def test_meta_unsets_each_retired_front_matter_field(git_kb: Kb, field: str) -> None:
    _prepare(git_kb)
    page = git_kb.content / PAGE
    if field in {"kind", "private", "recheck"}:
        page.write_bytes(
            page.read_bytes().replace(b"title: A\r\n", f"title: A\r\n{field}: old\r\n".encode())
        )
        git_kb.git("commit", "-qam", "Set retired page field")
    assert f"{field}:" in page.read_text(encoding="utf-8").split("---", 2)[1]
    _start(git_kb)

    _ok(git_kb, "edit", "meta", PAGE, field, "--unset")

    front_matter = (git_kb.content / PAGE).read_text(encoding="utf-8").split("---", 2)[1]
    assert f"{field}:" not in front_matter


def test_meta_title_edit_leaves_a_different_h1_and_prints_a_note(git_kb: Kb) -> None:
    kb = git_kb
    _prepare(kb)
    _start(kb, OTHER)

    result = _ok(kb, "edit", "meta", OTHER, "title", "Another title")

    assert "Note: kept the existing H1 because it differs from the old title." in result
    text = (kb.content / OTHER).read_text(encoding="utf-8")
    assert 'title: "Another title"\n' in text
    assert "\n# C\n" in text
    assert f"{OTHER}:7: warning: front-matter title differs from H1" in _ok(kb, "lint", OTHER)


def test_page_commands_refuse_conflicts_and_writes_outside_scope(git_kb: Kb) -> None:
    kb = git_kb
    _prepare(kb)
    new = ("new", NEW_PAGE, "--template", "page", "--title")
    _refused(kb, (*new, "B"), "start a batch")
    _refused(kb, ("edit", "meta", PAGE, "ttl", "--unset"), "start a batch")
    _start(kb)
    _refused(kb, (*new, " OTHER\t page "), f"already used by {OTHER}")
    _refused(kb, (*new, "B", "--alias", "other  ALIAS"), f"already used by {OTHER}")
    _refused(kb, (*new, "B", "--alias", " OTHER PAGE "), f"already used by {OTHER}")
    _refused(
        kb,
        ("new", "knowledge/../escape.md", "--template", "page", "--title", "B"),
        "expected a Markdown path under knowledge/",
    )
    _refused(kb, ("new", OTHER, "--template", "page", "--title", "D"), "path already exists")
    _refused(kb, ("edit", "meta", PAGE, "title", "Other Alias"), f"already used by {OTHER}")
    _refused(kb, ("edit", "meta", PAGE, "updated", "--unset"), "unsupported front-matter field")
    _refused(kb, ("edit", "meta", PAGE, "ttl", "30"), "Usage:")
    _refused(kb, ("edit", "meta", OTHER, "title", "D"), "outside the batch scope")
    _refused(
        kb, ("resolve", QUESTION, "--answer", "Retired.", "--obsolete"), "finish the page batch"
    )
    assert (kb.content / QUESTION).is_file()
    _refused(kb, ("edit", "append", f"{OTHER}#top"), "outside the batch scope", stdin="Later.\n")
    assert not (kb.content / NEW_PAGE).exists()

    _ok(kb, *new, "B")
    _refused(
        kb,
        ("new", "knowledge/duplicate.md", "--template", "page", "--title", " b "),
        f"already used by {NEW_PAGE}",
    )
    _ok(kb, "edit", "meta", NEW_PAGE, "aliases", "--add", "Bee")
    _ok(kb, "edit", "replace", f"{NEW_PAGE}#top", stdin="This is the lead.\n")
    findings = _ok(kb, "lint", NEW_PAGE)
    assert [line for line in findings.splitlines() if line.startswith(f"{NEW_PAGE}:")] == [
        f"{NEW_PAGE}:1: warning: V3: orphan page has no inbound links from other knowledge pages"
    ]
    assert "## Related\n" in (kb.content / NEW_PAGE).read_text(encoding="utf-8")

    other = kb.content / OTHER
    original = other.read_bytes()
    other.write_bytes(original + b"Out of scope.\n")
    _refused(kb, ("curate", "finish"), "uncommitted changes outside the batch")
    other.write_bytes(original)
    _ok(kb, "curate", "finish")


def test_page_writes_scan_text_and_refuse_ignored_paths(git_kb: Kb) -> None:
    kb = git_kb
    _prepare(kb)
    (kb.content / ".gitignore").write_text("knowledge/ignored.md\n", encoding="utf-8")
    kb.git("add", "--", ".gitignore")
    kb.git("commit", "-qm", "Ignore a local file")
    _start(kb)
    original = (kb.content / PAGE).read_bytes()

    secret = 'password = "hunter2hunter2"'
    _refused(kb, ("new", NEW_PAGE, "--template", "page", "--title", secret), "possible secret")
    _refused(kb, ("edit", "meta", PAGE, "aliases", "--add", secret), "possible secret")
    _refused(
        kb,
        ("new", "knowledge/ignored.md", "--template", "page", "--title", "Ignored"),
        "Git ignores the page path",
    )
    assert not (kb.content / NEW_PAGE).exists()
    assert (kb.content / PAGE).read_bytes() == original


def test_finish_publishes_page_batches_to_origin(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _prepare(kb)
    kb.git("push", "-q", "origin", "main")
    run = _start(kb, OTHER)
    _ok(kb, "edit", "meta", OTHER, "aliases", "--add", "Another name")

    assert "Published: origin/main" in _ok(kb, "curate", "finish", run)
    assert kb.git("rev-parse", "origin/main") == kb.git("rev-parse", "HEAD")
    assert f"Page scope:\n- {PAGE}\n- {OTHER}" in kb.git("log", "-1", "--format=%B")


def test_finish_closes_an_empty_page_batch_without_committing_or_pushing(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    _prepare(kb)
    kb.git("push", "-q", "origin", "main")
    before = kb.git("rev-parse", "HEAD")
    remote_before = kb.git("rev-parse", "origin/main")
    run = _start(kb)
    manifest = kb.content / "observations" / "batches" / f"{run}.json"
    assert manifest.is_file()

    assert _ok(kb, "curate", "finish") == f"Closed batch {run} with nothing to publish.\n"

    assert not manifest.exists()
    assert kb.git("status", "--porcelain") == ""
    assert kb.git("rev-parse", "HEAD") == before
    assert kb.git("rev-parse", "origin/main") == remote_before
    _start(kb)


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ((), "Usage: kb curate start"),
        ((PAGE, "--max-bytes", "1200"), "Usage: kb curate start"),
        (("sources/missing.md",), "expected a Markdown path under knowledge/"),
        (("knowledge/missing.md",), "no such page"),
        ((PAGE, PAGE), "duplicate paths"),
        ((PAGE, "--title", "two\nlines"), "title must be a nonempty single line"),
    ],
)
def test_page_batch_rejects_invalid_scope(git_kb: Kb, args: tuple[str, ...], message: str) -> None:
    _prepare(git_kb)
    _refused(git_kb, ("curate", "start", "--pages", *args), message)
    assert git_kb.git("status", "--porcelain") == ""
