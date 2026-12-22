"""Exercise the private record lifecycle through the installed commands."""

import json
from pathlib import Path

from .harness import Kb, run_git

NOTE = "20261024T094659-8d6fecbe.md"
SECOND = "20261025T180000-1f2e3d4c.md"
ARTICLE = "knowledge/infra/nas.md"
OWNER = "repo:example.org/team/importer"


def ok(kb: Kb, *words: str, stdin: str | None = None, cwd: Path | None = None) -> str:
    result = kb(*words, stdin=stdin, cwd=cwd)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def start(kb: Kb, name: str = NOTE) -> str:
    return (
        ok(kb, "curate", "start", "--no-sync", "--max-bytes", "10000", name)
        .split("Created batch: ")[1]
        .splitlines()[0]
    )


def draft(kb: Kb, batch: str) -> str:
    payload = json.dumps(
        {
            "facts": [
                {
                    "claim": "Empty subtitles lose author information.",
                    "basis": "observed",
                    "target": OWNER,
                },
                {
                    "claim": "Traefik starts first.",
                    "basis": "observed",
                    "target": "wiki",
                    "outcome": "duplicate",
                    "destination": ARTICLE + "#1",
                },
            ]
        }
    )
    ok(kb, "curate", "extract", batch, NOTE, stdin=payload)
    return payload


def finish(kb: Kb, batch: str, name: str = NOTE) -> str:
    ok(kb, "curate", "complete", batch, name, "--disposition", "extracted")
    return ok(kb, "curate", "finish", batch, "--no-push")


def test_draft_replay_support_delivery_and_archive(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb)
    payload = draft(kb, batch)
    manifest = kb.content / f"observations/batches/{batch}.json"
    before = manifest.read_bytes()
    ok(kb, "curate", "extract", batch, NOTE, stdin=payload)
    assert manifest.read_bytes() == before
    assert "Empty subtitles" in ok(kb, "curate", "next", batch)
    assert "2 draft" in ok(kb, "curate", "status", batch)
    assert OWNER in finish(kb, batch)
    assert len(list((kb.content / "facts/archived").glob("*.md"))) == 1
    assert kb.git("status", "--porcelain") == ""
    word = ok(kb, "facts", "list").split()[0]
    assert "Empty subtitles" in ok(kb, "read", word)
    project = kb.home / "project"
    project.mkdir()
    run_git(project, "init", "-q")
    run_git(project, "remote", "add", "origin", "git@example.org:team/importer.git")
    assert word in ok(kb, "facts", "list", "--here", cwd=project)
    second = start(kb, SECOND)
    ok(kb, "curate", "extract", second, SECOND, stdin=json.dumps({"support": [word]}))
    settle = (
        "facts",
        "settle",
        word,
        "--outcome",
        "filed",
        "--destination",
        "https://example.org/team/importer/issues/7",
    )
    assert "open curation batch" in kb(*settle, cwd=project).stderr
    finish(kb, second, SECOND)
    assert "origin" in kb(*settle).stderr
    ok(kb, *settle, cwd=project)
    assert ok(kb, "facts", "list") == ""
    assert "issues/7" in ok(kb, "facts", "read", word)
    assert manifest.read_bytes() != before
    assert kb.git("status", "--porcelain") == ""
    assert "already settled" in kb(*settle, cwd=project).stderr


def test_incorporation_checks_section_and_staged_bytes(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb)
    path = kb.content / ARTICLE
    content = path.read_text(encoding="utf-8")
    path.write_text(content.replace("one pool", "two pools"), encoding="utf-8")
    claim = {
        "claim": "Add a delay before Plex.",
        "target": "wiki",
        "basis": "decision",
        "outcome": "incorporated",
        "destination": ARTICLE + "#1",
    }
    payload = json.dumps({"facts": [claim]})
    extract = ("curate", "extract", batch, NOTE)
    assert "section is unchanged" in kb(*extract, stdin=payload).stderr
    path.write_text(content.replace("then Plex", "wait, then Plex"), encoding="utf-8")
    ok(kb, *extract, stdin=payload)
    ok(kb, "curate", "complete", batch, NOTE, "--disposition", "extracted")
    path.write_text(content, encoding="utf-8")
    assert "section is unchanged" in kb("curate", "finish", batch, "--no-push").stderr
    path.write_text(content.replace("then Plex", "wait, then Plex"), encoding="utf-8")
    ok(kb, "curate", "finish", batch, "--no-push")


def test_invalid_drafts_do_not_replace_saved_work(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb)
    draft(kb, batch)
    manifest = kb.content / f"observations/batches/{batch}.json"
    before = manifest.read_bytes()
    extract = ("curate", "extract", batch, NOTE)
    for bad in ("", "[]", '{"support":["../secret"]}', '{"facts":[{}]}'):
        assert kb(*extract, stdin=bad).returncode == 1
        assert manifest.read_bytes() == before
    secret = 'password = "hunter2hunter2"'
    result = kb(
        *extract,
        stdin=json.dumps({"facts": [{"claim": secret, "target": "wiki", "basis": "observed"}]}),
    )
    assert result.returncode == 1 and "secret" in result.stderr and "hunter" not in result.stderr
    assert manifest.read_bytes() == before
    ok(kb, *extract, stdin="{}")
    assert kb("curate", "complete", batch, NOTE, "--disposition", "extracted").returncode == 1
    ok(
        kb,
        "curate",
        "complete",
        batch,
        NOTE,
        "--disposition",
        "ephemeral",
        "--reason",
        "One-off lookup",
    )
    ok(kb, "curate", "finish", batch, "--no-push")
    assert not (kb.content / "facts").exists()
    assert "NAS" in ok(kb, "read", f"observations/archived/{NOTE}")


def test_project_commit_receipt_and_sync(remote_git_kb: Kb) -> None:
    kb = remote_git_kb
    batch = start(kb)
    draft(kb, batch)
    finish(kb, batch)
    ok(kb, "sync")
    project = kb.home / "project"
    project.mkdir()
    run_git(project, "init", "-q")
    run_git(project, "remote", "add", "origin", "https://example.org/team/importer.git")
    (project / "README.md").write_text("Retain authors.", encoding="utf-8")
    run_git(project, "add", "README.md")
    run_git(project, "commit", "-m", "Accept delivery")
    sha = run_git(project, "rev-parse", "HEAD").strip()
    word = ok(kb, "facts", "list", "--here", cwd=project).split()[0]
    args = ("facts", "settle", word, "--outcome", "incorporated", "--commit", sha, "--destination")
    assert kb(*args, "missing", cwd=project).returncode == 1
    ok(kb, *args, "README.md", cwd=project)
    ok(kb, "sync")
    assert sha in ok(kb, "read", word)
    assert kb.git("rev-parse", "HEAD") == kb.git("rev-parse", "origin/main")


def test_retry_after_first_fact_was_written(git_kb: Kb) -> None:
    import subprocess
    import sys

    kb = git_kb
    batch = start(kb)
    draft(kb, batch)
    complete = ["curate", "complete", batch, NOTE, "--disposition", "extracted"]
    script = (
        "from kb import cli, facts\n"
        "publish=facts.publish\n"
        "def interrupt(*args):\n"
        "    publish(*args)\n"
        "    raise OSError('interrupted after link')\n"
        "facts.publish=interrupt\n"
        f"raise SystemExit(cli.main({complete!r}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=kb.home,
        env=kb.environment({}),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 1 and "interrupted after link" in result.stderr
    paths = list((kb.content / "facts").glob("*/*.md"))
    assert len(paths) == 1
    saved = paths[0].read_bytes()
    assert "extracted" in kb("curate", "next", batch).stdout
    ok(kb, *complete)
    assert len(list((kb.content / "facts").glob("*/*.md"))) == 2
    assert paths[0].read_bytes() == saved
    paths[0].write_bytes(saved.replace(b"Empty subtitles", b"Changed subtitles"))
    assert "extraction intent" in kb("curate", "finish", batch, "--no-push").stderr
    paths[0].write_bytes(saved)
    ok(kb, "curate", "finish", batch, "--no-push")
    assert kb.git("status", "--porcelain") == ""


def test_two_clones_add_support_and_settle(remote_git_kb: Kb) -> None:
    from dataclasses import replace

    kb = remote_git_kb
    batch = start(kb)
    draft(kb, batch)
    finish(kb, batch)
    ok(kb, "sync")
    assert kb.origin is not None
    clone = kb.home / "clone"
    run_git(kb.home, "clone", "-q", str(kb.origin), str(clone))
    peer = replace(kb, content=clone)
    word = ok(kb, "facts", "list").split()[0]
    old_claim = ok(kb, "read", word)
    second = start(peer, SECOND)
    ok(peer, "curate", "extract", second, SECOND, stdin=json.dumps({"support": [word]}))
    finish(peer, second, SECOND)
    project = kb.home / "project"
    project.mkdir()
    run_git(project, "init", "-q")
    run_git(project, "remote", "add", "origin", "https://example.org/team/importer.git")
    ok(
        kb,
        "facts",
        "settle",
        word,
        "--outcome",
        "filed",
        "--destination",
        "local:issue-7",
        cwd=project,
    )
    closed = ok(kb, "read", word)
    assert old_claim.split("---\n")[-1] == closed.split("---\n")[-1]
    ok(kb, "sync")
    ok(peer, "sync")
    assert ok(peer, "read", word) == closed
    assert word.removeprefix("fact:") in peer.git(
        "show", f"HEAD:observations/batches/{second}.json"
    )
