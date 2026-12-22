"""Publication rules: which changes are articles, which remove an existing path, and what blocks.

Git supplies the changes, and the commands print the verdict. The classification functions
are pure. Validation reads the content repository's files through corpus and lint, and it
writes nothing.
"""

import hashlib
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from kb import corpus, curation, lint, locators, model, snapshot

ARTICLES = lint.ARTICLES_ROOT
SOURCES = "sources"
ARCHIVED = "observations/archived"
PENDING = "observations/pending"
BATCHES = "observations/batches"
PUBLISHED_ROOTS = (f"{ARTICLES}/", f"{SOURCES}/", "questions/")


@dataclass(frozen=True)
class Change:
    """One path that differs from the comparison commit.

    status is Git's status letter. old_path is set only for renames and copies.
    """

    status: str
    path: str
    old_path: str | None = None


@dataclass(frozen=True)
class Verdict:
    """Blocking errors, warnings relevant to the change, and preexisting findings."""

    blocking: tuple[lint.Finding, ...]
    warnings: tuple[lint.Finding, ...]
    preexisting: tuple[lint.Finding, ...]

    def preexisting_lines(self) -> list[str]:
        """List unchanged reference errors and summarize the remaining findings."""
        references = [
            finding
            for finding in self.preexisting
            if finding.severity == "error" and finding.reference is not None
        ]
        remaining_count = len(self.preexisting) - len(references)
        lines: list[str] = []
        if references:
            lines.append(f"Preexisting (not blocking): {len(references)}")
            lines.extend(f"  {finding}" for finding in references)
        if remaining_count:
            warning_count = sum(finding.severity == "warning" for finding in self.preexisting)
            label = "warnings" if remaining_count == warning_count else "findings"
            lines.append(
                f"Preexisting {label} in unchanged articles: {remaining_count} "
                "(run kb lint for details)"
            )
        return lines


def is_article(path: str) -> bool:
    """Whether a content-relative path is a Markdown article under knowledge/."""
    return path.startswith(f"{ARTICLES}/") and path.endswith(".md")


def is_published(path: str) -> bool:
    """Whether a changed path belongs to the publication set by its directory."""
    return path.startswith(PUBLISHED_ROOTS)


def parse_name_status(output: str) -> list[Change]:
    """Changes from `git diff --name-status -z` output, whose renames and copies name two paths."""
    fields = output.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    changes: list[Change] = []
    index = 0
    while index < len(fields):
        status = fields[index][:1]
        if status in {"R", "C"}:
            changes.append(Change(status, fields[index + 2], fields[index + 1]))
            index += 3
        else:
            changes.append(Change(status, fields[index + 1]))
            index += 2
    return changes


def changed_articles(changes: Iterable[Change]) -> tuple[str, ...]:
    """Articles added, modified, copied, renamed, or type-changed, by their new path."""
    return tuple(
        sorted(
            {change.path for change in changes if change.status != "D" and is_article(change.path)}
        )
    )


def vanished_paths(changes: Iterable[Change]) -> frozenset[str]:
    """Paths that no longer exist after the change: deleted files and the old names of renames."""
    found: set[str] = set()
    for change in changes:
        if change.status == "D":
            found.add(change.path)
        elif change.status == "R" and change.old_path is not None:
            found.add(change.old_path)
    return frozenset(found)


def proposed_paths(current: Iterable[str], changes: Sequence[Change]) -> frozenset[str]:
    """The paths of the tree that results from applying changes to the current paths."""
    written = {change.path for change in changes if change.status != "D"}
    return (frozenset(current) | written) - vanished_paths(changes)


def misplaced_records(batch: curation.Batch, paths: Collection[str]) -> list[str]:
    """What the paths of a proposed commit get wrong about a settled batch's own records.

    The commit holds the manifest and every completed member's archive, and it no longer holds
    the pending copy. Git status cannot show this, because it leaves out files that Git ignores.
    """
    complete = [member for member in batch.members if member.status == "complete"]
    required = [f"{BATCHES}/{batch.id}.json"]
    required.extend(f"{ARCHIVED}/{member.filename}" for member in complete)
    problems = [f"does not contain {path}" for path in required if path not in paths]
    removed = [f"{PENDING}/{member.filename}" for member in complete]
    problems.extend(f"still contains {path}" for path in removed if path in paths)
    return problems


def altered_records(root: Path, batch: curation.Batch, proposed: snapshot.GitFiles) -> list[str]:
    """The batch records whose proposed content differs from what was validated.

    proposed holds every path that misplaced_records requires. A Git filter can make it differ
    from the worktree. Line-ending normalization is allowed, because kb init configures it.
    """
    manifest = f"{BATCHES}/{batch.id}.json"
    altered: list[str] = []
    if not _holds_batch(proposed.files[manifest][1], batch):
        altered.append(manifest)
    for member in batch.members:
        if member.status != "complete":
            continue
        path = f"{ARCHIVED}/{member.filename}"
        content = proposed.files[path][1]
        if hashlib.sha256(content).hexdigest() == member.archive_sha256:
            continue
        original = (root / path).read_bytes()
        is_recorded = hashlib.sha256(original).hexdigest() == member.archive_sha256
        if not is_recorded or content != original.replace(b"\r\n", b"\n"):
            altered.append(path)
    return altered


def _holds_batch(content: bytes, batch: curation.Batch) -> bool:
    try:
        return curation.load_batch(content.decode("utf-8")) == batch
    except (UnicodeDecodeError, curation.StateError):
        return False


def topology_change(changes: Iterable[Change]) -> bool:
    """Whether an existing path under knowledge/ or sources/, or an archive, is removed or moved.

    A pending observation that moves to the archive is not a topology change: the archive
    side is an addition, and the pending side is not one of the protected roots.
    """
    for path in vanished_paths(changes):
        if path.startswith((f"{ARTICLES}/", f"{SOURCES}/")):
            return True
        if path.startswith(f"{ARCHIVED}/") and path.endswith(".md"):
            return True
    return False


def classify(
    findings: Iterable[lint.Finding],
    changed: frozenset[str],
    vanished: frozenset[str],
    *,
    previously_invalid: frozenset[tuple[str, str, str]] | None = None,
) -> Verdict:
    """Classify findings by severity and relevance to the proposed change.

    Errors in changed articles block. With a baseline, reference errors in unchanged
    articles block only if the reference was valid before. Without a baseline, reference
    errors with removed targets block.
    """
    blocking: list[lint.Finding] = []
    warnings: list[lint.Finding] = []
    preexisting: list[lint.Finding] = []
    for finding in findings:
        broken_reference = finding.target is not None and finding.target in vanished
        if previously_invalid is not None and finding.reference is not None:
            kind, destination = finding.reference
            broken_reference = (finding.path, kind, destination) not in previously_invalid
        if finding.path not in changed and not broken_reference:
            preexisting.append(finding)
        elif finding.severity == "error":
            blocking.append(finding)
        else:
            warnings.append(finding)
    return Verdict(tuple(blocking), tuple(warnings), tuple(preexisting))


def validate(
    root: Path,
    changes: Sequence[Change],
    *,
    content: snapshot.Content | None = None,
    baseline: snapshot.Content | None = None,
) -> Verdict:
    """Lint every article against the selected snapshot (the worktree by default).

    Changed articles must decode as UTF-8. References are checked across all articles
    to find every citation to a removed target.
    """
    changed = frozenset(changed_articles(changes))
    vanished = vanished_paths(changes)
    content = snapshot.Worktree(root) if content is None else content
    documents: dict[str, model.Document] = {}
    findings: list[lint.Finding] = []
    for relpath in sorted(set(content.markdown_files()) | changed):
        try:
            raw = content.read_bytes(relpath)
        except (ValueError, OSError) as error:
            findings.append(lint.Finding(relpath, 1, "error", f"cannot read article: {error}"))
            continue
        documents[relpath] = model.parse(relpath, corpus.decode_text(raw))
        if relpath in changed:
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError:
                findings.append(lint.Finding(relpath, 1, "error", "article is not valid UTF-8"))
        findings.extend(lint.check_document(documents[relpath]))
    pages = list(documents)
    for relpath in pages:
        findings.extend(
            lint.reference_findings(
                root, documents[relpath], documents, content=content, pages=pages
            )
        )
    previously_invalid = None if baseline is None else _invalid_references(root, baseline)
    return classify(findings, changed, vanished, previously_invalid=previously_invalid)


def _invalid_references(root: Path, content: snapshot.Content) -> frozenset[tuple[str, str, str]]:
    """Identify invalid baseline references independently of line numbers or error wording."""
    documents: dict[str, model.Document] = {}
    for path in content.markdown_files():
        try:
            raw = content.read_bytes(path)
        except (ValueError, OSError):
            continue
        documents[path] = model.parse(path, corpus.decode_text(raw))
    invalid: set[tuple[str, str, str]] = set()
    pages = list(documents)
    for path in pages:
        for finding in lint.reference_findings(
            root, documents[path], documents, content=content, pages=pages
        ):
            if finding.reference is not None:
                kind, destination = finding.reference
                invalid.add((finding.path, kind, destination))
    return frozenset(invalid)


def render_message(
    run_id: str, batch: curation.Batch, changes: Iterable[Change], content: snapshot.Content
) -> str:
    """The finishing commit's message, rendered from the manifest and the publication set.

    Lists are complete.
    """
    listed = sorted(changes, key=lambda change: change.path)
    complete = [member for member in batch.members if member.status == "complete"]
    dispositions = Counter(member.disposition for member in complete)
    statuses = Counter(member.status for member in batch.members)
    lines = [
        f"Curate {run_id}: {dispositions['incorporated']} incorporated, "
        f"{dispositions['duplicate']} duplicate, {dispositions['ephemeral']} ephemeral, "
        + (f"{dispositions['extracted']} extracted, " if dispositions["extracted"] else "")
        + f"{statuses['deferred']} deferred, {statuses['dropped']} dropped",
        "",
    ]
    articles = [change for change in listed if is_article(change.path)]
    if articles:
        lines.append("Articles changed:")
        lines.extend(f"- {change.path} ({_change_word(change)})" for change in articles)
        lines.append("")
    lines.append("Outcomes:")
    anchors = _destination_anchors(
        (destination for member in complete for destination in member.destinations), content
    )
    lines.extend(f"- {_outcome(member, anchors)}" for member in batch.members)
    questions = [
        change.path
        for change in listed
        if change.status in {"A", "C", "R"} and change.path.startswith("questions/resolved/")
    ]
    if questions:
        lines.extend(["", "Questions resolved:"])
        lines.extend(f"- {path}" for path in questions)
    return "\n".join(lines) + "\n"


def _change_word(change: Change) -> str:
    if change.status in {"A", "C"}:
        return "added"
    if change.status == "D":
        return "deleted"
    if change.status == "R" and change.old_path is not None:
        return f"renamed from {change.old_path}"
    return "modified"


def _outcome(member: curation.Member, anchors: dict[str, str]) -> str:
    if member.status != "complete":
        return f"{member.filename}: {member.status} ({member.reason or ''})"
    if member.disposition == "extracted":
        return f"{member.filename}: extracted -> " + ", ".join((*member.facts, *member.support))
    if member.disposition == "ephemeral":
        return f"{member.filename}: ephemeral ({member.reason or ''})"
    destinations = ", ".join(
        anchors.get(destination.locator, destination.locator) for destination in member.destinations
    )
    return f"{member.filename}: {member.disposition} -> {destinations}"


def _destination_anchors(
    destinations: Iterable[curation.Destination], content: snapshot.Content
) -> dict[str, str]:
    """Use the staged headings, including those the batch does not cite."""
    anchors: dict[str, str] = {}
    article_slugs: dict[str, dict[str, str]] = {}
    for destination in destinations:
        path, _, fragment = destination.locator.partition("#")
        if not locators.NUMBERED.fullmatch(fragment):
            continue
        if path not in article_slugs:
            document = model.parse(path, corpus.decode_text(content.read_bytes(path)))
            article_slugs[path] = locators.section_slugs(document)
        slug = article_slugs[path].get(fragment)
        if slug:
            anchors[destination.locator] = f"{path}#{slug}"
    return anchors
