"""Publication rules: which changes are articles, which remove an existing path, and what blocks.

Git supplies the changes, and the commands print the verdict. The classification functions
are pure. Validation reads the content repository's files through corpus and lint, and it
writes nothing.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from kb import corpus, curation, lint, locators, model, names, snapshot, source_records
from kb.link_index import LinkIndex

ARTICLES = "knowledge"
SOURCES = "sources"
ARCHIVED = "observations/archived"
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
            lines.extend(f"  {finding}" for finding in references)
        if remaining_count:
            warning_count = sum(finding.severity == "warning" for finding in self.preexisting)
            label = "warnings" if remaining_count == warning_count else "findings"
            lines.append(
                f"Preexisting {label} in unchanged articles: {remaining_count} "
                "(run kb lint --verbose for details)"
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
    changed_sources = source_records.changed_paths(
        [(change.status, change.path, change.old_path) for change in changes]
    )
    changed = frozenset(changed_articles(changes))
    changed_publication = changed | changed_sources
    vanished = vanished_paths(changes)
    content = snapshot.Worktree(root) if content is None else content
    documents: dict[str, model.Document] = {}
    findings: list[lint.Finding] = []
    findings.extend(_source_findings(root, changes, content, baseline))
    page_names: list[names.PageName] = []
    for relpath in sorted(set(content.markdown_files()) | changed):
        try:
            canonical = content.resolve(relpath)
            raw = content.read_bytes(canonical)
        except (ValueError, OSError) as error:
            findings.append(lint.Finding(relpath, 1, "error", f"cannot read article: {error}"))
            continue
        documents[relpath] = model.parse(relpath, corpus.decode_text(raw))
        if canonical == relpath and is_article(relpath):
            page_names.extend(names.declared(documents[relpath]))
        if relpath in changed:
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError:
                findings.append(lint.Finding(relpath, 1, "error", "article is not valid UTF-8"))
        findings.extend(lint.check_document(documents[relpath]))
    findings.extend(lint.name_findings(page_names))
    for relpath in list(documents):
        findings.extend(
            lint.reference_findings(root, documents[relpath], documents, content=content)
        )
    previously_invalid = None
    previous_orphans: set[str] = set()
    if baseline is not None:
        baseline_documents = _read_documents(baseline)
        previously_invalid = _invalid_references(root, baseline, baseline_documents)
        previous_orphans = set(
            LinkIndex(root, content=baseline, documents=baseline_documents).orphans()
        )
    verdict = classify(
        findings, changed_publication, vanished, previously_invalid=previously_invalid
    )
    if baseline is None and not changed and not any(is_article(path) for path in vanished):
        return verdict
    warnings = list(verdict.warnings)
    preexisting = list(verdict.preexisting)
    for finding in lint.orphan_findings(LinkIndex(root, content=content, documents=documents)):
        if finding.path in previous_orphans and finding.path not in changed:
            preexisting.append(finding)
        else:
            warnings.append(finding)
    return Verdict(verdict.blocking, tuple(warnings), tuple(preexisting))


def _source_findings(
    root: Path,
    changes: Sequence[Change],
    content: snapshot.Content,
    baseline: snapshot.Content | None,
) -> list[lint.Finding]:
    """Apply V5 to every existing source path affected by the publication."""
    findings: list[lint.Finding] = []
    for change in changes:
        if change.status == "R" and change.old_path is not None:
            path = change.old_path
            status = "D"
        elif change.path.startswith(f"{SOURCES}/") and change.status in {"M", "D", "T"}:
            path = change.path
            status = change.status
        else:
            continue
        if not path.startswith(f"{SOURCES}/"):
            continue
        if baseline is None:
            findings.append(
                lint.Finding(path, 1, "error", "V5: cannot verify a source record without HEAD")
            )
            continue
        if not _source_exists(root, baseline, path):
            continue
        previous = _source_bytes(root, baseline, path)
        current = _source_bytes(root, content, path)
        message: str | None
        if previous is None:
            message = (
                "V5: existing source records cannot be deleted"
                if status == "D"
                else "V5: existing source records allow only adding superseded_by"
            )
        else:
            message = source_records.immutable_change(status, previous, current)
        if message is not None:
            findings.append(lint.Finding(path, 1, "error", message))
    return findings


def _source_bytes(root: Path, content: snapshot.Content, path: str) -> bytes | None:
    """Read a regular source file from a snapshot without following source symlinks."""
    if isinstance(content, snapshot.GitFiles):
        entry = content.files.get(path)
        if entry is None or entry[0] not in {"100644", "100755"}:
            return None
        return entry[1]
    target = root / path
    current = root
    for part in path.split("/"):
        current = current / part
        if current.is_symlink():
            return None
    if not target.is_file():
        return None
    return target.read_bytes()


def _source_exists(root: Path, content: snapshot.Content, path: str) -> bool:
    """Whether a source path existed in the snapshot, including a symlink entry."""
    if isinstance(content, snapshot.GitFiles):
        return path in content.files
    target = root / path
    current = root
    for part in path.split("/"):
        current = current / part
        if current.is_symlink():
            return False
    return target.exists()


def _read_documents(content: snapshot.Content) -> dict[str, model.Document]:
    documents: dict[str, model.Document] = {}
    for path in content.markdown_files():
        try:
            raw = content.read_bytes(path)
        except (ValueError, OSError):
            continue
        documents[path] = model.parse(path, corpus.decode_text(raw))
    return documents


def _invalid_references(
    root: Path, content: snapshot.Content, documents: dict[str, model.Document]
) -> frozenset[tuple[str, str, str]]:
    """Identify invalid baseline references independently of line numbers or error wording."""
    invalid: set[tuple[str, str, str]] = set()
    for path in list(documents):
        for finding in lint.reference_findings(root, documents[path], documents, content=content):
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
    summary = (
        f"{dispositions['incorporated']} incorporated, "
        f"{dispositions['duplicate']} duplicate, {dispositions['ephemeral']} ephemeral, "
        f"{statuses['deferred']} deferred, {statuses['dropped']} dropped"
    )
    if batch.pages:
        summary = f"page batch ({batch.title})" if batch.title else "page batch"
    lines = [f"Curate {run_id}: {summary}", ""]
    if batch.pages:
        removed = vanished_paths(listed)
        scope = [page for page in batch.pages if page in removed or content.is_file(page)]
        lines.extend(["Page scope:", *(f"- {page}" for page in scope), ""])
    articles = [change for change in listed if is_article(change.path)]
    if articles:
        lines.append("Articles changed:")
        lines.extend(f"- {change.path} ({_change_word(change)})" for change in articles)
        lines.append("")
    sources = [change for change in listed if change.path.startswith(f"{SOURCES}/")]
    if sources:
        lines.append("Source records changed:")
        lines.extend(f"- {change.path} ({_change_word(change)})" for change in sources)
        lines.append("")
    if batch.questions:
        updated_questions = [change.path for change in listed if change.path in batch.questions]
        if updated_questions:
            lines.extend(
                [
                    "Open questions updated:",
                    *(f"- {path}" for path in updated_questions),
                    "",
                ]
            )
    if not batch.pages:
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
