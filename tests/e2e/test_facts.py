"""Exercise the private record lifecycle through the installed commands."""

import json
from dataclasses import replace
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


ADOPTION = "Durable fact extraction is enabled. All writers support schema 4."


def enable_facts(kb: Kb) -> None:
    policy = kb.content / "AGENTS.md"
    if not policy.exists():
        policy.write_text(ADOPTION + "\n", encoding="utf-8")
        kb.git("add", "AGENTS.md")
        kb.git("commit", "-qm", "Enable fact extraction in fixture")


def start(kb: Kb, name: str = NOTE, *, adopt: bool = True) -> str:
    if adopt:
        enable_facts(kb)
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


def test_replay_preserves_draft_and_publishes_mixed_outcomes(git_kb: Kb) -> None:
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
    assert manifest.read_bytes() != before


def test_support_batch_blocks_delivery_until_finish(git_kb: Kb) -> None:
    kb = git_kb
    word = park(kb, OWNER)
    assert "Original" in ok(kb, "read", word)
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


def test_normalize_targets_and_refuse_external_receipts(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb)
    extract = ("curate", "extract", batch, NOTE)
    payload = {
        "target": "repo:GitHub.com/Team/Importer.git",
        "claim": "Fix import",
        "basis": "observed",
    }
    for change in (
        {"outcome": "incorporated", "commit": "a" * 40, "destination": "no/such/file"},
        {"basis": "banana"},
    ):
        result = kb(*extract, stdin=json.dumps({"facts": [payload | change]}))
        assert result.returncode == 1, result.stdout
    ok(kb, *extract, stdin=json.dumps({"facts": [payload]}))
    ok(kb, "curate", "complete", batch, NOTE, "--disposition", "extracted")
    assert "extracted=1" in ok(kb, "curate", "status", batch)
    ok(kb, "curate", "finish", batch, "--no-push")
    project = kb.home / "importer"
    project.mkdir()
    run_git(project, "init", "-q")
    run_git(project, "remote", "add", "origin", "git@github.com:team/Importer.git")
    assert "Fix import" in ok(kb, "facts", "list", "--here", cwd=project)
    run_git(project, "remote", "set-url", "origin", "https://github.com/team/other.git")
    assert "github.com/team/other" in ok(kb, "facts", "list", "--here", cwd=project)


def test_skill_receipt_needs_the_named_skill(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb)
    ok(
        kb,
        "curate",
        "extract",
        batch,
        NOTE,
        stdin=json.dumps(
            {"facts": [{"claim": "Follow policy", "basis": "decision", "target": "skill:example"}]}
        ),
    )
    finish(kb, batch)
    word = ok(kb, "facts", "list").split()[0]
    receipt = ("facts", "settle", word, "--outcome", "incorporated", "--destination")
    (kb.home / "README.md").write_text("Unrelated", encoding="utf-8")
    assert kb(*receipt, "README.md").returncode == 1
    (kb.home / "example").mkdir()
    (kb.home / "example/SKILL.md").write_text(
        "---\nname: other\n---\nFollow policy", encoding="utf-8"
    )
    assert "skill name" in kb(*receipt, "example/SKILL.md").stderr
    (kb.home / "example/SKILL.md").write_text(
        "---\nname: example\n---\nFollow policy", encoding="utf-8"
    )
    ok(kb, *receipt, "example/SKILL.md")


def park(kb: Kb, target: str = "wiki") -> str:
    batch = start(kb)
    ok(
        kb,
        "curate",
        "extract",
        batch,
        NOTE,
        stdin=json.dumps({"facts": [{"claim": "Original", "basis": "observed", "target": target}]}),
    )
    finish(kb, batch)
    return ok(kb, "facts", "list").split()[0]


def test_correct_completed_extraction_and_close_predecessor(git_kb: Kb) -> None:
    kb = git_kb
    old = park(kb)
    batch = start(kb, SECOND)
    extract = ("curate", "extract", batch, SECOND)
    payload = {
        "claim": "First attempt",
        "target": "wiki",
        "supersedes": old[5:],
        "basis": "decision",
    }
    ok(kb, *extract, stdin=json.dumps({"facts": [payload]}))
    ok(kb, "curate", "complete", batch, SECOND, "--disposition", "extracted")
    revised = json.dumps({"facts": [payload | {"claim": "Replacement"}]})
    ok(kb, *extract, stdin=revised)
    ok(kb, "curate", "finish", batch, "--no-push")
    listing = ok(kb, "facts", "list")
    assert "Replacement" in listing and len(listing.splitlines()) == 1
    assert "superseded" in ok(kb, "facts", "read", old)
    assert kb(*extract, stdin=revised).returncode == 1
    new = listing.split()[0]
    assert kb("curate", "dismiss", new).returncode == 1
    ok(kb, "curate", "dismiss", new, "--reason", "Out of scope")
    assert "Out of scope" in ok(kb, "facts", "read", new)
    assert not ok(kb, "facts", "list")


def test_two_members_cannot_replace_one_claim(git_kb: Kb) -> None:
    kb = git_kb
    enable_facts(kb)
    from kb import facts

    prior = facts.Fact(
        "20261222-0000000000000001",
        "2026-12-22",
        "20261222T120000-aabbccdd",
        ("observations/archived/old.md",),
        "observed",
        "wiki",
        "Original",
    )
    (kb.content / facts.OPEN).mkdir(parents=True)
    (kb.content / prior.path).write_text(prior.render(), encoding="utf-8")
    kb.git("add", prior.path)
    kb.git("commit", "-qm", "Seed predecessor")
    batch = (
        ok(kb, "curate", "start", "--no-sync", "--max-bytes", "10000", NOTE, SECOND)
        .split("Created batch: ")[1]
        .splitlines()[0]
    )
    payload = json.dumps(
        {
            "facts": [
                {"target": "wiki", "claim": "Update", "basis": "decision", "supersedes": prior.id}
            ]
        }
    )
    ok(kb, "curate", "extract", batch, NOTE, stdin=payload)
    assert "competing successors" in kb("curate", "extract", batch, SECOND, stdin=payload).stderr
    assert "saved draft" in kb("curate", "defer", batch, NOTE, "--reason", "Later").stderr
    other = replace(prior, id="20261222-0000000000000002", supersedes=prior.id)
    (kb.content / other.path).write_text(other.render(), encoding="utf-8")
    assert (
        "competing successors"
        in kb("curate", "complete", batch, NOTE, "--disposition", "extracted").stderr
    )
    assert (kb.content / "observations/pending" / NOTE).exists()


def test_interrupted_settlement_requires_exact_receipt(git_kb: Kb) -> None:
    from kb import facts

    kb = git_kb
    word = park(kb, "local:test")
    original = facts.read(kb.content, word)
    closed = replace(original, outcome="filed", destination="local:7", settled="2026-12-23")
    (kb.content / facts.ARCHIVED).mkdir()
    (kb.content / closed.path).write_text(closed.render(), encoding="utf-8")
    (kb.content / original.path).unlink()
    args = ("facts", "settle", word, "--outcome", "filed", "--destination")
    assert kb(*args, "local:8").returncode == 1
    kb.git("add", "facts")
    ok(kb, *args, "local:7")
    assert facts.read(kb.content, word) == closed
    assert not kb.git("status", "--porcelain")


def test_settlement_guardrails_and_rollback(git_kb: Kb) -> None:
    kb = git_kb
    word = park(kb, "local:test")
    args = ("facts", "settle", word, "--outcome", "filed", "--destination")
    result = kb(*args, 'password = "hunter2hunter2"')
    assert "secret" in result.stderr and "hunter" not in result.stderr
    dirty = kb.content / "unrelated"
    dirty.touch()
    assert "uncommitted" in kb(*args, "local:7").stderr
    dirty.unlink()
    hook = kb.content / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_bytes(b"#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    assert "facts: commit failed" in kb(*args, "local:7").stderr
    assert word in ok(kb, "facts", "list")
    assert not kb.git("status", "--porcelain")


def test_untracked_wiki_receipt_and_malformed_fact(git_kb: Kb) -> None:
    kb = git_kb
    word = park(kb)
    article = kb.content / "knowledge/new.md"
    article.write_bytes((kb.content / ARTICLE).read_bytes())
    result = kb(
        "facts", "settle", word, "--outcome", "duplicate", "--destination", "knowledge/new.md#1"
    )
    assert "must be committed" in result.stderr
    bad = kb.content / "facts/open/broken.md"
    bad.write_bytes(b"broken")
    for args in (("lint",), ("lint", "facts"), ("facts", "list")):
        assert "facts/open/broken.md" in kb(*args).stderr


def test_finish_rechecks_evidence_and_filtered_claim(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb, SECOND)
    source = "observations/archived/other.md"
    file = kb.content / source
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(b"evidence")
    claim = {
        "claim": "Original",
        "basis": "observed",
        "target": "wiki",
        "sources": [f"observations/archived/{SECOND}", source],
    }
    ok(kb, "curate", "extract", batch, SECOND, stdin=json.dumps({"facts": [claim]}))
    ok(kb, "curate", "complete", batch, SECOND, "--disposition", "extracted")
    file.unlink()
    assert "source" in kb("curate", "finish", batch, "--no-push").stderr
    ok(
        kb,
        "curate",
        "extract",
        batch,
        SECOND,
        stdin=json.dumps({"facts": [claim | {"sources": [f"observations/archived/{SECOND}"]}]}),
    )
    kb.git("config", "filter.alter.clean", "sed s/Original/Changed/")
    (kb.content / ".git/info/attributes").write_bytes(b"facts/open/*.md filter=alter\n")
    assert "staged fact changed" in kb("curate", "finish", batch, "--no-push").stderr


def test_version_two_refuses_extraction(git_kb: Kb) -> None:
    from .test_curate import _member, _write_batch

    kb = git_kb
    batch = "20261026T120000-12345678"
    _write_batch(
        kb, batch, [_member(NOTE, (kb.content / "observations/pending" / NOTE).read_bytes())]
    )
    assert "modern batch" in kb("curate", "extract", batch, NOTE, stdin="{}").stderr


def test_settlement_refuses_a_filtered_receipt(git_kb: Kb) -> None:
    kb = git_kb
    word = park(kb, "local:test")
    kb.git("config", "filter.alter.clean", "sed s/Original/Changed/")
    (kb.content / ".git/info/attributes").write_bytes(b"facts/archived/*.md filter=alter\n")
    result = kb("facts", "settle", word, "--outcome", "filed", "--destination", "local:7")
    assert "staged settlement differs" in result.stderr
    assert "Original" in ok(kb, "facts", "list")
    assert not kb.git("status", "--porcelain")


def test_replace_completed_claim_on_later_day(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb)
    payload = draft(kb, batch)
    ok(kb, "curate", "complete", batch, NOTE, "--disposition", "extracted")
    record = next((kb.content / "facts/archived").glob("*.md"))
    result = kb("curate", "extract", batch, NOTE, stdin=payload, env={"KB_TODAY": "2026-10-27"})
    assert result.returncode == 0, result.stderr
    assert 'settled: "2026-10-27"' in record.read_text(encoding="utf-8")
    ok(kb, "curate", "finish", batch, "--no-push")


def test_replace_completed_claim_after_heading_rename(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb)
    payload = draft(kb, batch)
    ok(kb, "curate", "complete", batch, NOTE, "--disposition", "extracted")
    record = next((kb.content / "facts/archived").glob("*.md"))
    article = kb.content / ARTICLE
    article.write_bytes(article.read_bytes().replace(b"Restart order", b"Service order"))
    ok(kb, "curate", "extract", batch, NOTE, stdin=payload)
    assert "Service order" in record.read_text(encoding="utf-8")
    ok(kb, "curate", "finish", batch, "--no-push")


def test_search_and_read_corrected_archived_claim(git_kb: Kb) -> None:
    from kb import facts

    kb = git_kb
    batch = start(kb)
    draft(kb, batch)
    finish(kb, batch)
    prior = next(iter(facts.records(kb.content, facts.ARCHIVED)))
    saved = (kb.content / prior.path).read_bytes()
    old = "fact:" + prior.id
    assert old not in ok(kb, "facts", "list")
    result = ok(kb, "facts", "search", "traefik", "FIRST")
    assert old in result and "duplicate" in result and "Empty subtitles" not in result
    assert "Empty subtitles" in ok(kb, "facts", "search", "subtitles")
    batch = start(kb, SECOND)
    correction = {
        "target": "wiki",
        "claim": "Restart the proxy last.",
        "basis": "decision",
        "supersedes": prior.id,
    }
    ok(kb, "curate", "extract", batch, SECOND, stdin=json.dumps({"facts": [correction]}))
    finish(kb, batch, SECOND)
    successor = ok(kb, "facts", "search", "proxy").split()[0]
    report = ok(kb, "facts", "read", old)
    assert successor in report and "superseded" in report.lower()
    assert (kb.content / prior.path).read_bytes() == saved


def test_extraction_requires_committed_adoption(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb, adopt=False)
    manifest = kb.content / f"observations/batches/{batch}.json"
    saved = manifest.read_bytes()
    assert "kb curate extract" not in ok(kb, "curate", "next", batch)
    (kb.content / "AGENTS.md").write_text(ADOPTION, encoding="utf-8")
    result = kb("curate", "extract", batch, NOTE, stdin="{}")
    assert result.returncode == 1 and "AGENTS.md" in result.stderr
    assert manifest.read_bytes() == saved


def test_next_offers_valid_extraction_commands(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb)
    extract = f"kb curate extract {batch} {NOTE}"
    assert "Commands:\n  " + extract in ok(kb, "curate", "next", batch)
    draft(kb, batch)
    commands = ok(kb, "curate", "next", batch).split("Commands:\n")[-1]
    assert extract in commands
    assert f"kb curate complete {batch} {NOTE} --disposition extracted" in commands
    assert "--disposition incorporated" not in commands and "kb curate defer" not in commands


def test_draft_error_identifies_claim_without_echoing_prose(git_kb: Kb) -> None:
    kb = git_kb
    batch = start(kb)
    first = {"target": "wiki", "basis": "observed", "claim": "First"}
    second = first | {"claim": "Private prose"}
    cases: list[tuple[dict[str, object], str]] = [
        ({"basis": "unsourced"}, "unsourced"),
        ({"target": "unknown-owner"}, "unknown-owner"),
        (
            {"sources": [f"observations/archived/{NOTE}", "observations/archived/missing.md"]},
            "missing.md",
        ),
        ({"outcome": "incorporated", "destination": ARTICLE + "#1"}, ARTICLE + "#1"),
    ]
    for updates, detail in cases:
        result = kb(
            "curate", "extract", batch, NOTE, stdin=json.dumps({"facts": [first, second | updates]})
        )
        assert result.returncode == 1
        assert "claim 2" in result.stderr and detail in result.stderr
        assert "Private prose" not in result.stderr


def test_dismiss_rejects_secret_reason(git_kb: Kb) -> None:
    kb = git_kb
    word = park(kb)
    before = kb.git("rev-parse", "HEAD")
    result = kb("curate", "dismiss", word, "--reason", 'password = "hunter2hunter2"')
    assert result.returncode == 1 and "secret" in result.stderr and "hunter" not in result.stderr
    assert kb.git("rev-parse", "HEAD") == before
    assert word in ok(kb, "facts", "list")


def test_failed_finish_restores_open_predecessor(git_kb: Kb) -> None:
    kb = git_kb
    old = park(kb)
    before = ok(kb, "facts", "read", old)
    batch = start(kb, SECOND)
    claim = {"target": "wiki", "basis": "decision", "claim": "Replacement", "supersedes": old[5:]}
    ok(kb, "curate", "extract", batch, SECOND, stdin=json.dumps({"facts": [claim]}))
    ok(kb, "curate", "complete", batch, SECOND, "--disposition", "extracted")
    hook = kb.content / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_bytes(b"#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    assert "commit failed" in kb("curate", "finish", batch, "--no-push").stderr
    assert old in ok(kb, "facts", "list")
    assert ok(kb, "facts", "read", old) == before
    hook.unlink()
    ok(kb, "curate", "finish", batch, "--no-push")
    assert old not in ok(kb, "facts", "list")
