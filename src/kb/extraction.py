"""Replaceable private drafts, durable extraction intent and publication checks."""

import hashlib
import json
from dataclasses import replace
from datetime import date
from pathlib import Path

from kb import curation, destination_rules, facts, git, snapshot
from kb.errors import KbError

ADOPTION = "Durable fact extraction is enabled. All writers support schema 4."


def enabled(root: Path, batch: curation.Batch) -> bool:
    """Keep an existing extraction recoverable if rollout is paused."""
    if batch.schema_version == curation.FACT_SCHEMA_VERSION:
        return True
    if batch.schema_version == 2:
        return False
    policy = git.run(root, "show", "HEAD:./AGENTS.md")
    return policy.returncode == 0 and ADOPTION in policy.stdout.splitlines()


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise KbError("curate: repeated extraction field")
    return result


def prepare(
    root: Path, batch: curation.Batch, member: curation.Member, text: str, today: date
) -> curation.Batch:
    amending = member.status == "complete" and member.disposition == "extracted"
    if (member.status != "pending" and not amending) or batch.schema_version == 2:
        raise KbError("curate: extraction needs a pending member in a modern batch")
    if not enabled(root, batch):
        raise KbError(
            "curate: extraction is disabled in committed AGENTS.md. Use the existing article outcomes."
        )
    try:
        data = json.loads(text, object_pairs_hook=_object)
    except ValueError as error:
        raise KbError("curate: invalid extraction JSON") from error
    if not isinstance(data, dict) or set(data) - {"facts", "support"}:
        raise KbError("curate: expected facts and/or support")
    claims = data.get("facts", [])
    support = data.get("support", [])
    if (
        not isinstance(claims, list)
        or not isinstance(support, list)
        or not all(isinstance(v, str) for v in support)
    ):
        raise KbError("curate: facts and support must be arrays")
    references = tuple(facts.read(root, word).id for word in support)
    if len(set(references)) != len(references):
        raise KbError("curate: duplicate support link")
    drafts = []
    for number, item in enumerate(claims, 1):
        try:
            if not isinstance(item, dict):
                raise KbError("expected a fact object")
            fact = _claim(root, batch, member, item, today)
            if fact.path not in member.facts and (root / fact.path).exists():
                raise KbError(f"duplicate fact ID {fact.id}")
            drafts.append(fact.render())
        except (ValueError, KbError) as error:
            detail = str(error).removeprefix("curate: ").removeprefix("facts: ")
            raise KbError(f"curate: claim {number} in {member.filename}: {detail}") from error
    updated = replace(
        member,
        drafts=tuple(drafts),
        support=references,
        status="archiving" if amending else "pending",
    )
    if amending and not (drafts or references):
        raise KbError("curate: supply a replacement extraction or support")
    result = curation.replace_member(
        replace(batch, schema_version=curation.FACT_SCHEMA_VERSION), updated
    )
    if amending:
        for path, digest in zip(member.facts, member.fact_hashes, strict=True):
            old = facts.read_path(root, path)
            if old.batch != batch.id or hashlib.sha256(old.render().encode()).hexdigest() != digest:
                raise KbError(f"curate: cannot replace changed fact {path}")
    validate_drafts(root, result)
    return result


def validate_drafts(root: Path, batch: curation.Batch) -> None:
    """Check every pending claim together, excluding replaced, unpublished files."""
    drafts = [facts.parse(text) for m in batch.members for text in m.drafts]
    replaced = {path for m in batch.members if m.status == "archiving" for path in m.facts}
    if not replaced and not any(f.supersedes or f.destination.startswith("fact:") for f in drafts):
        if len({f.id for f in drafts}) != len(drafts):
            raise KbError("curate: duplicate fact ID")
        return
    existing = [
        f
        for folder in (facts.OPEN, facts.ARCHIVED)
        for f in facts.records(root, folder)
        if f.path not in replaced
    ]
    published = {f.id for f in existing if f.batch != batch.id}
    for f in drafts:
        if f.supersedes and f.supersedes not in published:
            raise KbError("curate: supersede a published fact only, amend this batch with extract")
    facts.validate_graph([*existing, *drafts])
    ids = {f.id for f in [*existing, *drafts]}
    for member in batch.members:
        for name in member.support:
            if name not in ids:
                raise KbError(f"curate: missing supported fact {name}")


def _claim(
    root: Path, batch: curation.Batch, member: curation.Member, item: dict[str, object], today: date
) -> facts.Fact:
    origin = f"observations/archived/{member.filename}"
    data = dict(item)
    sources = data.pop("sources", [origin])
    if (
        not isinstance(sources, list)
        or not all(isinstance(s, str) for s in sources)
        or not any(s.split("#", 1)[0] == origin for s in sources)
    ):
        raise KbError("curate: sources must include the selected observation")
    allowed = {
        "claim",
        "basis",
        "target",
        "outcome",
        "destination",
        "reason",
        "supersedes",
        "commit",
    }
    fields = {k: v for k, v in data.items() if isinstance(v, str)}
    if (
        len(fields) != len(data)
        or set(fields) - allowed
        or not {"claim", "basis", "target"} <= fields.keys()
    ):
        raise KbError(
            "curate: supply text for claim, basis and target and supported optional fields"
        )
    fields["target"] = facts.normalize_target(fields["target"])
    if fields.get("outcome") and (
        fields["target"] != "wiki"
        or fields["outcome"] not in {"incorporated", "duplicate", "dismissed"}
    ):
        raise KbError("curate: extract external deliveries as open claims only")
    canonical = json.dumps([batch.id, origin, item | {"target": fields["target"]}], sort_keys=True)
    name = batch.id[:8] + "-" + hashlib.sha256(canonical.encode()).hexdigest()[:16]
    outcome = fields.get("outcome", "")
    fact = facts.Fact(
        id=name,
        batch=batch.id,
        created=batch.created[:10],
        sources=tuple(sources),
        settled=today.isoformat() if outcome else "",
        **fields,
    )
    if (
        fact.target == "wiki"
        and fact.outcome in {"duplicate", "incorporated"}
        and not fact.destination.startswith("fact:")
    ):
        destination = destination_rules.requested(root, [fact.destination], "incorporated", None)[0]
        fact = replace(fact, destination=destination.locator, heading=destination.heading or "")
    fact.validate()
    facts.validate_sources(root, fact, member.filename if member.status == "pending" else "")
    check_destination(root, batch, fact, snapshot.Worktree(root))
    return fact


def check_destination(
    root: Path, batch: curation.Batch, fact: facts.Fact, content: snapshot.Content
) -> None:
    if (
        fact.target == "wiki"
        and fact.outcome in {"duplicate", "incorporated"}
        and not fact.destination.startswith("fact:")
    ):
        destination_rules.check_section(
            root,
            batch,
            curation.Destination(fact.destination, fact.heading),
            content,
            incorporated=fact.outcome == "incorporated",
        )


def materialize(
    root: Path, git_directory: Path, batch: curation.Batch, member: curation.Member
) -> curation.Member:
    previous = dict(zip(member.facts, member.fact_hashes, strict=True))
    paths = []
    for text in member.drafts:
        fact = facts.parse(text)
        if fact.batch != batch.id:
            raise KbError("curate: mismatched fact batch")
        facts.validate_sources(root, fact)
        facts.publish(root, git_directory, fact, previous.get(fact.path))
        paths.append(fact.path)
    for path, digest in previous.items():
        if path in paths or not (root / path).exists():
            continue
        old = facts.read_path(root, path)
        if old.batch != batch.id or hashlib.sha256(old.render().encode()).hexdigest() != digest:
            raise KbError(f"curate: cannot replace changed fact {path}")
        (root / path).unlink()
    hashes = tuple(hashlib.sha256(text.encode()).hexdigest() for text in member.drafts)
    return replace(member, drafts=(), facts=tuple(paths), fact_hashes=hashes, status="complete")


def check_publication(root: Path, batch: curation.Batch, content: snapshot.Content) -> None:
    if batch.schema_version != curation.FACT_SCHEMA_VERSION:
        return
    seen: set[str] = set()
    for member in batch.members:
        for path, digest in zip(member.facts, member.fact_hashes, strict=True):
            fact = facts.read_path(root, path)
            if hashlib.sha256(fact.render().encode()).hexdigest() != digest:
                raise KbError(f"curate: {path} differs from extraction intent")
            if fact.batch != batch.id or path in seen or not content.is_file(path):
                raise KbError(f"curate: expected one fact from batch {batch.id} at {path}")
            if content.read_bytes(path).decode().replace("\r\n", "\n") != fact.render():
                raise KbError("curate: staged fact changed")
            if not any(
                s.split("#", 1)[0] == f"observations/archived/{member.filename}"
                for s in fact.sources
            ):
                raise KbError("curate: fact does not cite member")
            facts.validate_sources(root, fact)
            check_destination(root, batch, fact, content)
            seen.add(path)
        for name in member.support:
            supported = facts.read(root, name)
            if not content.is_file(supported.path):
                raise KbError("curate: missing supported fact in commit")
    if isinstance(content, snapshot.GitFiles):
        facts.validate_graph(facts.snapshot_records(content))


def supersessions(
    root: Path, batch: curation.Batch, baseline: snapshot.GitFiles
) -> list[facts.Fact]:
    """Derive closures from committed bytes so a retry cannot bless a changed claim."""
    closed = []
    for member in batch.members:
        for path in member.facts:
            successor = facts.read_path(root, path)
            if not successor.supersedes:
                continue
            source = f"{facts.OPEN}/{successor.supersedes}.md"
            if source in baseline.files:
                prior = facts.parse(baseline.read_bytes(source).decode())
                if prior.path != source:
                    raise KbError(f"curate: bad predecessor {source}")
                closed.append(
                    replace(
                        prior,
                        outcome="superseded",
                        settled=successor.created,
                        destination="fact:" + successor.id,
                    )
                )
    return closed


def close_predecessors(root: Path, directory: Path, closed: list[facts.Fact]) -> None:
    for fact in closed:
        source = fact.original().path
        if (root / source).exists():
            if facts.read_path(root, source) != fact.original():
                raise KbError(f"curate: predecessor changed at {source}")
        elif not (root / fact.path).exists():
            raise KbError(f"curate: missing predecessor {source}")
        facts.publish(root, directory, fact)
        (root / source).unlink(missing_ok=True)


def restore_predecessors(root: Path, directory: Path, closed: list[facts.Fact]) -> None:
    """Leave a failed finish editable without treating a correction as published."""
    for fact in closed:
        if not (root / fact.path).exists() or facts.read_path(root, fact.path) != fact:
            continue
        facts.publish(root, directory, fact.original())
        (root / fact.path).unlink()
