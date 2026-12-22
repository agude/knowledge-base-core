"""Replaceable private drafts, durable extraction intent and publication checks."""

import hashlib
import json
from dataclasses import replace
from datetime import date
from pathlib import Path

from kb import curation, destination_rules, facts, snapshot
from kb.errors import KbError


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise KbError("curate: repeated extraction field")
    return result


def prepare(
    root: Path, batch: curation.Batch, member: curation.Member, text: str, today: date
) -> curation.Batch:
    if member.status != "pending" or batch.schema_version == 2:
        raise KbError("curate: extraction needs a pending member in a modern batch")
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
    for item in claims:
        if not isinstance(item, dict):
            raise KbError("curate: expected a fact object")
        fact = _claim(root, batch, member, item, today)
        if fact.render() in drafts or any(
            (root / folder / f"{fact.id}.md").exists() for folder in (facts.OPEN, facts.ARCHIVED)
        ):
            raise KbError("curate: duplicate fact ID")
        drafts.append(fact.render())
    if drafts:
        new = [facts.parse(text) for text in drafts]
        if any(
            f.supersedes or f.destination.startswith("fact:") or f.outcome == "superseded"
            for f in new
        ):
            facts.validate_graph(
                [*facts.records(root, facts.OPEN), *facts.records(root, facts.ARCHIVED), *new]
            )
    updated = replace(member, drafts=tuple(drafts), support=references)
    return curation.replace_member(replace(batch, schema_version=4), updated)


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
    canonical = json.dumps([batch.id, origin, item], sort_keys=True)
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
    facts.validate_sources(root, fact, member.filename)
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
    paths = []
    for text in member.drafts:
        fact = facts.parse(text)
        if fact.batch != batch.id:
            raise KbError("curate: mismatched fact batch")
        facts.validate_sources(root, fact)
        facts.publish(root, git_directory, fact)
        paths.append(fact.path)
    hashes = tuple(hashlib.sha256(text.encode()).hexdigest() for text in member.drafts)
    return replace(member, drafts=(), facts=tuple(paths), fact_hashes=hashes, status="complete")


def check_publication(root: Path, batch: curation.Batch, content: snapshot.Content) -> None:
    if batch.schema_version != 4:
        return
    seen: set[str] = set()
    for member in batch.members:
        for path, digest in zip(member.facts, member.fact_hashes, strict=True):
            fact = facts.read_path(root, path)
            if hashlib.sha256(fact.render().encode()).hexdigest() != digest:
                raise KbError("curate: fact differs from extraction intent")
            if fact.batch != batch.id or path in seen or not content.is_file(path):
                raise KbError("curate: missing, duplicate or mismatched fact")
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
    facts.validate_graph([*facts.records(root, facts.OPEN), *facts.records(root, facts.ARCHIVED)])
