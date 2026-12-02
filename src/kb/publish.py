"""Publication rules: which changes are articles, which remove an existing path, and what blocks.

Git supplies the changes, and the commands print the verdict. The classification functions
are pure. Validation reads the content repository's files through corpus and lint, and it
writes nothing.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from kb import corpus, curation, git, lint, locators, model, names, snapshot, source_records
from kb.errors import KbError
from kb.link_index import LinkIndex

ARTICLES = "knowledge"
SOURCES = "sources"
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


def changed_open_questions(changes: Iterable[Change]) -> frozenset[str]:
    """The changed Markdown questions that remain under questions/open/."""
    return frozenset(
        change.path
        for change in changes
        if change.status != "D"
        and change.path.startswith("questions/open/")
        and change.path.endswith(".md")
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


def needs_validation(
    changes: Sequence[Change], indexed_paths: frozenset[str] | set[str] = frozenset()
) -> bool:
    """Whether a change requires article, source, or removed-target checks."""
    vanished = vanished_paths(changes)
    unresolved = frozenset(
        path
        for path in vanished
        if not path.startswith("observations/pending/")
        or path.replace("observations/pending/", "observations/archived/", 1) not in indexed_paths
    )
    return bool(unresolved) or _touches(changes, (f"{ARTICLES}/", f"{SOURCES}/", "questions/"))


def _touches(changes: Sequence[Change], prefixes: tuple[str, ...]) -> bool:
    return any(
        path is not None and path.startswith(prefixes)
        for change in changes
        for path in (change.path, change.old_path if change.status == "R" else None)
    )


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
    """Check records, vanished targets, and article lint for changes under knowledge/."""
    content = snapshot.Worktree(root) if content is None else content
    source_errors = v5_findings(changes, content, baseline)
    vanished = vanished_paths(changes)
    resolved = frozenset(
        path
        for path in vanished
        if path.startswith("questions/open/")
        and (entry := content.entry(path.replace("questions/open/", "questions/resolved/", 1)))
        is not None
        and entry[0] in snapshot.REGULAR_MODES
    )
    if not _touches(changes, (f"{ARTICLES}/",)):
        blocking = _vanished_findings(root, content, baseline, vanished - resolved)
        question_paths = _question_paths_for_validation(changes, content, vanished)
        question_findings = (
            lint.question_findings(root, content=content, paths=question_paths)
            if question_paths
            else []
        )
        baseline_paths = _baseline_question_paths(question_paths, baseline)
        baseline_invalid = None
        if baseline is not None and baseline_paths:
            baseline_invalid = _invalid_question_references(root, baseline, baseline_paths)
        question_verdict = classify(
            question_findings,
            changed_open_questions(changes),
            vanished,
            previously_invalid=baseline_invalid,
        )
        return Verdict(
            (*source_errors, *question_verdict.blocking, *blocking),
            question_verdict.warnings,
            question_verdict.preexisting,
        )

    verdict = _article_verdict(root, changes, content, baseline, resolved)
    return Verdict((*source_errors, *verdict.blocking), verdict.warnings, verdict.preexisting)


V6_REFERENT_AREAS = ("knowledge/", "sources/", "observations/")


def _question_paths_for_validation(
    changes: Sequence[Change], content: snapshot.Content, vanished: frozenset[str]
) -> frozenset[str]:
    """Select changed questions and questions whose V6 references may be affected."""
    open_paths = set(content.markdown_files("questions/open"))
    selected = set(changed_open_questions(changes)) & open_paths
    # Contexts, targets, and claims name only these areas, so a question moved to
    # questions/resolved/ never needs a content search.
    referents = frozenset(path for path in vanished if path.startswith(V6_REFERENT_AREAS))
    if referents:
        matches = content.matching_markdown(referents)
        selected.update(path for path in matches if path.startswith("questions/open/"))
    return frozenset(selected)


def _baseline_question_paths(
    current_paths: frozenset[str], baseline: snapshot.Content | None
) -> frozenset[str]:
    """Keep baseline question validation to paths used for the current comparison."""
    if baseline is None or not current_paths:
        return frozenset()
    baseline_paths = set(baseline.markdown_files("questions/open"))
    return current_paths & baseline_paths


def _article_verdict(
    root: Path,
    changes: Sequence[Change],
    content: snapshot.Content,
    baseline: snapshot.Content | None,
    resolved: frozenset[str],
) -> Verdict:
    """Lint the article corpus and compare references and orphans with HEAD."""
    changed = frozenset((*changed_articles(changes), *changed_open_questions(changes)))
    vanished = vanished_paths(changes)
    documents: dict[str, model.Document] = {}
    findings: list[lint.Finding] = []
    page_names: list[names.PageName] = []
    for relpath in sorted(set(content.markdown_files()) | set(changed_articles(changes))):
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
            finding
            for finding in lint.reference_findings(
                root, documents[relpath], documents, content=content
            )
            if finding.target not in resolved
        )
    findings.extend(lint.question_findings(root, content=content))
    previously_invalid = None
    previous_orphans: set[str] = set()
    if baseline is not None:
        baseline_documents = _read_documents(baseline)
        previously_invalid = _invalid_references(root, baseline, baseline_documents)
        previous_orphans = set(
            LinkIndex(root, content=baseline, documents=baseline_documents).orphans()
        )
    verdict = classify(findings, changed, vanished, previously_invalid=previously_invalid)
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


def _source_changes(changes: Sequence[Change]) -> Iterable[tuple[str, str]]:
    """Select new sources and changes to existing Markdown records."""
    for change in changes:
        if change.status == "R" and change.old_path and source_records.is_record(change.old_path):
            yield "D", change.old_path
        if change.status in {"A", "C", "R"} and change.path.startswith(f"{SOURCES}/"):
            yield "A", change.path
        if change.status in {"M", "D"} and source_records.is_record(change.path):
            yield change.status, change.path
        if change.status == "T" and change.path.startswith(f"{SOURCES}/"):
            yield change.status, change.path


def v5_findings(
    changes: Sequence[Change], index: snapshot.Content, baseline: snapshot.Content | None
) -> list[lint.Finding]:
    """Check source modes, new record metadata, and immutable records against HEAD."""
    findings: list[lint.Finding] = []
    for status, path in _source_changes(changes):
        if status == "A":
            entry = index.entry(path)
            if entry is None or entry[0] not in snapshot.REGULAR_MODES:
                problems = ["new source entries must be regular files"]
            elif source_records.is_record(path):
                problems = source_records.added_problems(path, entry[1], index)
            else:
                problems = []
        elif status == "T":
            entry = index.entry(path)
            if entry is None or entry[0] not in snapshot.REGULAR_MODES:
                problems = ["source entries must be regular files"]
            elif source_records.is_record(path):
                problem = _existing_source_problem(status, path, index, baseline)
                problems = [problem] if problem is not None else []
            else:
                problems = []
        else:
            problem = _existing_source_problem(status, path, index, baseline)
            problems = [problem] if problem is not None else []
        findings.extend(lint.Finding(path, 1, "error", f"V5: {problem}") for problem in problems)
    return findings


def record_range_findings(
    git_directory: Path, since: str, until: str | None = None
) -> list[lint.Finding]:
    """Check V5 source-record rules in every commit after ``since`` through ``until``."""
    directory = git_directory.expanduser().resolve()
    if not directory.is_dir():
        raise KbError(f"lint: Git directory is not a directory: {git_directory}")
    _require_full_sha(since, "--records-since")
    previous_commit = _bare_commit(directory, since, "baseline")
    current_commit = _bare_commit(directory, until or "HEAD", "range end")
    ancestry = git.run(
        directory,
        "--git-dir",
        str(directory),
        "merge-base",
        "--is-ancestor",
        previous_commit,
        current_commit,
    )
    if ancestry.returncode != 0:
        raise KbError(
            f"lint: --records-since commit {previous_commit} is not an ancestor of "
            f"range end {current_commit}"
        )

    commits = git.run(
        directory,
        "--git-dir",
        str(directory),
        "rev-list",
        "--reverse",
        "--topo-order",
        f"{previous_commit}..{current_commit}",
    )
    if commits.returncode != 0:
        raise KbError("lint: cannot list commits in the source-record range")

    findings: list[lint.Finding] = []
    empty_tree = _bare_empty_tree(directory)
    for commit_id in commits.stdout.splitlines():
        commit_info = git.run(
            directory,
            "--git-dir",
            str(directory),
            "rev-list",
            "--parents",
            "-n",
            "1",
            commit_id,
        )
        if commit_info.returncode != 0:
            raise KbError(f"lint: cannot read parents of commit {commit_id}")
        fields = commit_info.stdout.split()
        if not fields or fields[0] != commit_id:
            raise KbError(f"lint: Git returned malformed parent data for {commit_id}")
        parent_commit = fields[1] if len(fields) > 1 else empty_tree
        changed = git.run_bytes(
            directory,
            "--git-dir",
            str(directory),
            "diff",
            "--find-renames",
            "--name-status",
            "-z",
            parent_commit,
            commit_id,
            "--",
            "sources",
        )
        if changed.returncode != 0:
            detail = changed.stderr.decode("utf-8", errors="replace").rstrip("\n")
            raise KbError(f"lint: cannot compare source records: {detail or 'Git diff failed'}")
        try:
            changes = parse_name_status(changed.stdout.decode("utf-8"))
        except UnicodeDecodeError as error:
            raise KbError("lint: source-record paths must be valid UTF-8") from error

        baseline = (
            snapshot.read_head(
                directory,
                "lint",
                commit_id=parent_commit,
                git_directory=directory,
                paths=(SOURCES,),
            )
            if len(fields) > 1
            else snapshot.GitFiles(directory, {}, command="lint")
        )
        current = snapshot.read_head(
            directory,
            "lint",
            commit_id=commit_id,
            git_directory=directory,
            paths=(SOURCES,),
        )
        findings.extend(v5_findings(changes, current, baseline))
    return findings


def _require_full_sha(value: str, option: str) -> None:
    if len(value) not in {40, 64} or any(
        character not in "0123456789abcdefABCDEF" for character in value
    ):
        raise KbError(f"lint: {option} requires a full Git commit SHA")


def _bare_commit(git_directory: Path, revision: str, label: str) -> str:
    """Resolve one commit name through an explicit bare Git directory."""
    result = git.run(
        git_directory,
        "--git-dir",
        str(git_directory),
        "rev-parse",
        "--verify",
        "--end-of-options",
        f"{revision}^{{commit}}",
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise KbError(f"lint: cannot read {label} commit {revision}")
    return result.stdout.strip()


def _bare_empty_tree(git_directory: Path) -> str:
    """Resolve Git's empty tree object for validating root commits."""
    result = git.run_bytes(
        git_directory,
        "--git-dir",
        str(git_directory),
        "hash-object",
        "-t",
        "tree",
        "--stdin",
        input_bytes=b"",
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise KbError("lint: cannot resolve Git's empty tree")
    return result.stdout.decode("ascii").strip()


def _existing_source_problem(
    status: str, path: str, index: snapshot.Content, baseline: snapshot.Content | None
) -> str | None:
    if baseline is None:
        return "cannot verify a source record without HEAD"
    previous = baseline.entry(path)
    if previous is None:
        return None
    if status == "D":
        return "existing source records cannot be deleted"
    current = index.entry(path)
    if (
        current is None
        or previous[0] not in snapshot.REGULAR_MODES
        or current[0] != previous[0]
        or not source_records.only_adds_superseded_by(previous[1], current[1])
    ):
        return "existing source records allow only adding superseded_by"
    _, text = corpus.split_bom(current[1].decode("utf-8"))
    document = model.parse_front_matter(path, text)
    if not source_records.link_resolves(document, "superseded_by", index):
        return "superseded_by must name another regular Markdown record under sources/"
    return None


def _vanished_findings(
    root: Path,
    content: snapshot.Content,
    baseline: snapshot.Content | None,
    vanished: frozenset[str],
) -> tuple[lint.Finding, ...]:
    if not vanished:
        return ()
    documents = _read_documents(content, content.matching_markdown(vanished))
    findings = [
        finding
        for document in list(documents.values())
        for finding in lint.reference_findings(
            root, document, documents, content=content, targets=vanished
        )
    ]
    if baseline is None or not findings:
        return tuple(findings)
    previous_targets = set(vanished)
    for path in vanished:
        try:
            previous_targets.add(baseline.resolve(path))
        except ValueError:
            continue
    previous_documents = _read_documents(baseline, baseline.matching_markdown(previous_targets))
    previous = _invalid_references(
        root,
        baseline,
        previous_documents,
        targets=frozenset(previous_targets),
        include_questions=False,
    )
    return classify(findings, frozenset(), vanished, previously_invalid=previous).blocking


def _read_documents(
    content: snapshot.Content, paths: Iterable[str] | None = None
) -> dict[str, model.Document]:
    documents: dict[str, model.Document] = {}
    for path in content.markdown_files() if paths is None else paths:
        try:
            raw = content.read_bytes(path)
        except (ValueError, OSError):
            continue
        documents[path] = model.parse(path, corpus.decode_text(raw))
    return documents


def _invalid_references(
    root: Path,
    content: snapshot.Content,
    documents: dict[str, model.Document],
    *,
    targets: frozenset[str] | None = None,
    include_questions: bool = True,
) -> frozenset[tuple[str, str, str]]:
    """Identify invalid baseline references independently of line numbers or error wording."""
    invalid: set[tuple[str, str, str]] = set()
    for path in list(documents):
        for finding in lint.reference_findings(
            root, documents[path], documents, content=content, targets=targets
        ):
            if finding.reference is not None:
                kind, destination = finding.reference
                invalid.add((finding.path, kind, destination))
    if include_questions:
        for finding in lint.question_findings(root, content=content):
            if finding.reference is not None:
                kind, destination = finding.reference
                invalid.add((finding.path, kind, destination))
    return frozenset(invalid)


def _invalid_question_references(
    root: Path, content: snapshot.Content, paths: frozenset[str]
) -> frozenset[tuple[str, str, str]]:
    """Identify invalid question references without scanning unrelated article links."""
    return frozenset(
        (finding.path, *finding.reference)
        for finding in lint.question_findings(root, content=content, paths=paths)
        if finding.reference is not None
    )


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
    sources = [change for change in listed if source_records.is_record(change.path)]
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
