"""kb lint: check article structure and metadata without changing the content repository."""

import os
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from kb import args, corpus, lint, names, publish
from kb.args import Spec
from kb.context import load
from kb.errors import KbError
from kb.link_index import LinkIndex

WHO = "lint"
DEFAULT_PATH = "knowledge"
SPEC = Spec(
    usage=(
        "lint [PATH...] [--strict] [--verbose]\n"
        "       kb lint --stale [N]\n"
        "       kb lint --records-since SHA --git-dir BARE [--until SHA]"
    ),
    summary=(
        "Check article structure and metadata. PATH is under knowledge/ (default: all of "
        "knowledge/). --strict treats deprecation warnings as errors and applies V8 to every "
        "page.\n"
        "Without PATH or --strict, warnings are summarized unless you pass --verbose.\n"
        "--stale lists the oldest dates in Status and Open items (default: 20).\n"
        "--records-since checks V5 source-record immutability after SHA through BARE's HEAD, "
        "or --until SHA. SHA must be an ancestor of the range end."
    ),
    valued=frozenset({"--records-since", "--git-dir", "--until"}),
    switches=frozenset({"--strict", "--verbose", "--stale"}),
)


def run(words: Sequence[str]) -> int:
    """Run `kb lint` over one or more article paths."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0

    if "--records-since" in parsed.values:
        if (
            parsed.words
            or "--git-dir" not in parsed.values
            or parsed.switches
            or set(parsed.values) - {"--records-since", "--git-dir", "--until"}
        ):
            raise SPEC.usage_error()
        try:
            findings = publish.record_range_findings(
                Path(parsed.values["--git-dir"]),
                parsed.values["--records-since"],
                parsed.values.get("--until"),
            )
        except KbError as error:
            sys.stderr.write(f"{error}\n")
            return 2
        findings.sort(key=lambda finding: (finding.path, finding.line, finding.message))
        sys.stdout.write("\n".join(str(finding) for finding in findings))
        if findings:
            sys.stdout.write("\n")
        end = parsed.values.get("--until", "HEAD")
        sys.stdout.write(
            f"V5: {len(findings)} error(s) after {parsed.values['--records-since']} through {end}\n"
        )
        return 1 if findings else 0
    if "--git-dir" in parsed.values or "--until" in parsed.values:
        raise SPEC.usage_error()

    stale_limit = None
    paths_to_check = parsed.words
    if "--stale" in parsed.switches:
        if parsed.switches - {"--stale"} or len(parsed.words) > 1:
            raise SPEC.usage_error()
        stale_limit = (
            args.positive_int(parsed.words[0], "--stale")
            if parsed.words
            else lint.DEFAULT_STALE_LIMIT
        )
        paths_to_check = []

    try:
        context = load(os.environ, sys.platform, Path.home())
        paths = _article_paths(context.root, paths_to_check)
        question_scope = (
            frozenset(_scope_paths(context.root, paths_to_check)) if paths_to_check else None
        )
        documents = [corpus.read_document(context.root, path) for path in paths]
        if stale_limit is not None:
            for entry in lint.stale_dates(documents, stale_limit):
                sys.stdout.write(f"{entry.locator} | {entry.heading} | as of {entry.date}\n")
            return 0
        document_cache = {document.path: document for document in documents}
        findings = [
            finding
            for finding in lint.name_findings(names.scan(context.root, document_cache))
            if finding.path in document_cache
        ]
        if any(path.startswith("knowledge/") for path in document_cache):
            for path in dict.fromkeys(corpus.markdown_files(context.root, "knowledge")):
                if path.startswith("knowledge/") and path not in document_cache:
                    document_cache[path] = corpus.read_document(context.root, path)
            selected = set(paths)
            findings.extend(
                finding
                for finding in lint.orphan_findings(
                    LinkIndex(context.root, documents=document_cache)
                )
                if finding.path in selected
            )
        for document in documents:
            findings.extend(lint.check_document(document, strict="--strict" in parsed.switches))
        for document in documents:
            findings.extend(lint.reference_findings(context.root, document, document_cache))
        findings.extend(
            lint.question_findings(
                context.root, documents=document_cache, related_to=question_scope
            )
        )
    except KbError as error:
        if str(error).startswith((WHO, "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error

    if "--strict" in parsed.switches:
        findings = [
            replace(finding, severity="error") if finding.is_deprecation else finding
            for finding in findings
        ]
    findings.sort(
        key=lambda finding: (
            finding.path,
            finding.line,
            0 if finding.severity == "error" else 1,
            finding.message,
        )
    )
    errors = sum(finding.severity == "error" for finding in findings)
    warnings = len(findings) - errors
    show_all = bool(paths_to_check or parsed.switches & {"--strict", "--verbose"})
    summarize_warnings = warnings > 0 and not show_all
    lines = [str(finding) for finding in findings if show_all or finding.severity == "error"]
    if summarize_warnings:
        counts = Counter(
            finding.kind or finding.message for finding in findings if finding.severity == "warning"
        )
        lines.extend(f"warnings: {kind} ({counts[kind]})" for kind in sorted(counts))
    lines.append(_summary(errors, warnings, len(documents)))
    if summarize_warnings:
        lines.append("Pass PATH or --verbose to see all findings.")
    sys.stdout.write("\n".join(lines) + "\n")
    return 1 if errors else 0


def _article_paths(root: Path, supplied_paths: Sequence[str]) -> list[str]:
    """Resolve and deduplicate paths, rejecting anything outside knowledge/."""
    if not supplied_paths:
        return corpus.markdown_files(root, DEFAULT_PATH)

    matched_paths: set[str] = set()
    for supplied_path in supplied_paths:
        try:
            relpath = corpus.resolve_path(root, supplied_path, WHO)
        except KbError as error:
            if "resolves outside the content repository" in str(error):
                raise SPEC.usage_error() from error
            raise
        if relpath is None:
            raise KbError(f"{WHO}: no such path: {supplied_path}")
        if relpath != "knowledge" and not relpath.startswith("knowledge/"):
            raise SPEC.usage_error()
        matched_paths.update(corpus.markdown_files(root, relpath))
    return sorted(matched_paths)


def _scope_paths(root: Path, supplied_paths: Sequence[str]) -> list[str]:
    """Resolve the original lint scopes for filtering question context and target paths."""
    scopes = []
    for supplied_path in supplied_paths:
        resolved = corpus.resolve_path(root, supplied_path, WHO)
        if resolved is not None:
            scopes.append(resolved)
    return list(dict.fromkeys(scopes))


def _summary(errors: int, warnings: int, files: int) -> str:
    """The clean summary or the finding totals with singular nouns where needed."""
    if errors == 0 and warnings == 0:
        return f"Lint: 0 errors, 0 warnings in {files} file(s)"
    error_word = "error" if errors == 1 else "errors"
    warning_word = "warning" if warnings == 1 else "warnings"
    return f"Lint: {errors} {error_word}, {warnings} {warning_word} in {files} file(s)"
