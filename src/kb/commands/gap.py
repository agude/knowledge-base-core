"""kb gap: record and commit one attributed question in questions/open/."""

import os
import socket
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from kb import (
    areas,
    args,
    corpus,
    dates,
    footnotes,
    lint,
    locators,
    lock,
    model,
    observation,
    question,
    snapshot,
    write,
)
from kb.args import Spec
from kb.content_paths import fixed_directory
from kb.context import load
from kb.errors import KbError

WHO = "gap"
OPEN_QUESTIONS = "questions/open"
SPEC = Spec(
    usage=(
        "gap --title TITLE --body TEXT --context PATH "
        "[--kind gap|conflict] [--target ARTICLE[#SLUG] --claim TEXT=SOURCE ...]"
    ),
    summary=(
        "Record one attributed question in questions/open/ and commit it. Context paths must "
        "resolve under knowledge/ or sources/. Conflict questions need a target and at least "
        "two claims. The body is TEXT, or standard input when TEXT is -."
    ),
    valued=frozenset({"--title", "--body", "--context", "--kind", "--target"}),
    repeated=frozenset({"--claim"}),
)


@dataclass(frozen=True)
class GapArguments:
    title: str
    body: str
    context: str
    target: str | None
    claims: tuple[question.Claim, ...]


def run(words: Sequence[str]) -> int:
    """Run kb gap, then print the committed question's path."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if parsed.words:
        raise SPEC.usage_error()
    arguments = _arguments(parsed.values, parsed.repeated.get("--claim", ()))
    wait = _wait()
    root = _content_root()
    try:
        try:
            when = dates.now(os.environ)
        except KbError as error:
            raise KbError(f"{WHO}: {error}") from error
        fixed_directory(root, OPEN_QUESTIONS, command=WHO, create=False, optional=True)
        name = _record(
            root,
            arguments.title,
            arguments.context,
            arguments.body,
            wait,
            target=arguments.target,
            claims=arguments.claims,
            when=when,
        )
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except (OSError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(f"Wrote: {OPEN_QUESTIONS}/{name}\n")
    return 0


def _arguments(values: Mapping[str, str], supplied_claims: Sequence[str]) -> GapArguments:
    """Validate inputs before resolving the repository or taking its write lock."""
    title = values.get("--title")
    text = values.get("--body")
    context = values.get("--context")
    if title is None or text is None or context is None:
        raise SPEC.usage_error()
    kind = values.get("--kind", "gap")
    if kind not in {"gap", "conflict"}:
        raise KbError(f"{WHO}: --kind must be gap or conflict")
    target = values.get("--target")
    if kind == "conflict" and (target is None or len(supplied_claims) < 2):
        # Reject malformed invocations before acquiring the writer lock; V6 checks stored files.
        raise KbError(f"{WHO}: conflicts need --target and at least two --claim values")
    if kind == "gap" and (target is not None or supplied_claims):
        raise KbError(f"{WHO}: --target and --claim require --kind conflict")
    body = _read_stdin() if text == "-" else text
    try:
        observation.check_title(title)
        observation.check_body(body)
    except observation.InvalidArgument:
        raise SPEC.usage_error() from None
    claims = []
    for supplied in supplied_claims:
        claim_text, separator, source = supplied.rpartition("=")
        if not separator or not claim_text.strip() or not source.strip():
            raise KbError(f"{WHO}: --claim must be TEXT=SOURCE")
        if "\n" in claim_text or "\r" in claim_text:
            raise KbError(f"{WHO}: claim text must be one line")
        claims.append(question.Claim(claim_text.strip(), source.strip()))
    # This catches literal duplicates before locking; V6 also catches paths that canonicalize alike.
    if len(set(claims)) != len(claims):
        raise KbError(f"{WHO}: claims must not repeat the same text and source")
    return GapArguments(title, body, context, target, tuple(claims))


def _read_stdin() -> str:
    """Read the body from standard input and decode it as UTF-8."""
    try:
        return observation.read_text(sys.stdin.buffer.read())
    except UnicodeDecodeError as error:
        raise KbError(f"{WHO}: standard input is not UTF-8: {error.reason}") from error


def _wait() -> int:
    """The lock wait from KB_LOCK_WAIT. An invalid value is a usage error."""
    try:
        return lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise SPEC.usage_error() from None


def _content_root() -> Path:
    """The content repository, resolved as the read commands resolve it."""
    try:
        return load(os.environ, sys.platform, Path.home()).root
    except KbError as error:
        raise KbError(f"{WHO}: {error}") from error


def _record(
    root: Path,
    title: str,
    context: str,
    body: str,
    wait: int,
    *,
    target: str | None = None,
    claims: Sequence[question.Claim] = (),
    when: datetime,
) -> str:
    """Scan, validate against the index, publish, and commit the attributed question."""
    scanned = question.scan_text(title, context, body, target=target, claims=claims)
    labels = question.scan_labels(target, claims)

    def prepare() -> str:
        content = snapshot.read_index(root, lazy=True)
        resolver = areas.PathResolver(content)
        canonical_context = resolver.storage_area(context, WHO)
        canonical_target = None if target is None else _canonical_target(resolver, content, target)
        canonical_claims = _canonical_claims(resolver, claims)
        text = question.render(
            title,
            canonical_context,
            body,
            write.project(),
            observation.short_host(socket.gethostname()),
            when,
            target=canonical_target,
            claims=canonical_claims,
        )
        document = model.parse_front_matter(f"{OPEN_QUESTIONS}/new.md", text)
        findings = lint.question_document_findings(document, content=content, resolver=resolver)
        errors = [finding.message for finding in findings if finding.severity == "error"]
        if errors:
            raise KbError("\n".join(f"{WHO}: {message}" for message in errors))
        return text

    return write.publish_and_commit(
        root,
        OPEN_QUESTIONS,
        prepare,
        scanned,
        when,
        f"Ask: {title}",
        WHO,
        wait,
        sys.platform,
        lambda findings: question.refusal_lines(findings, labels),
    )


def _canonical_target(resolver: areas.PathResolver, content: snapshot.Content, value: str) -> str:
    """Store a staged article path and convert a numbered target to its heading slug."""
    locator = locators.parse_locator(value)
    try:
        path = resolver.canonical_file(
            locator.path,
            allowed_areas=("knowledge",),
            default_area="knowledge",
            field="target",
            who=WHO,
        )
        if path is None:
            return value
        if locator.fragment is None:
            return path
        document = model.parse(path, corpus.decode_text(content.read_bytes(path)))
    except (OSError, RuntimeError, ValueError):
        return value
    fragment = locator.fragment
    if locators.NUMBERED.fullmatch(fragment):
        fragment = locators.heading_anchor(document, fragment) or fragment
    return f"{path}#{fragment}"


def _canonical_claims(
    resolver: areas.PathResolver, claims: Sequence[question.Claim]
) -> tuple[question.Claim, ...]:
    """Store source paths in their canonical indexed area while preserving locators."""
    canonical: list[question.Claim] = []
    for claim in claims:
        if footnotes.is_personal_date(claim.source):
            canonical.append(claim)
            continue
        locator = locators.parse_locator(claim.source)
        path = resolver.canonical_file(
            locator.path,
            allowed_areas=("sources", "observations/archived"),
            default_area="sources",
            field="claim source",
            who=WHO,
        )
        if path is None:
            canonical.append(claim)
        else:
            suffix = "" if locator.fragment is None else f"#{locator.fragment}"
            canonical.append(question.Claim(claim.text, f"{path}{suffix}"))
    return tuple(canonical)
