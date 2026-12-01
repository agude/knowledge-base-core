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
    locators,
    lock,
    observation,
    question,
    secrets,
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
        "[--kind gap|conflict] [--target ARTICLE#SLUG --claim TEXT=SOURCE ...]"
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
        _preflight_secrets(arguments)
        context = areas.for_storage(root, arguments.context, WHO)
        _require_context(root, context)
        target = None if arguments.target is None else _target(root, arguments.target)
        claims = tuple(_claim_source(root, claim) for claim in arguments.claims)
        name = _record(
            root,
            arguments.title,
            context,
            arguments.body,
            wait,
            target=target,
            claims=claims,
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
    """Validate the question text and conflict options, with stdin support for the body."""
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
        claim_text, separator, source = supplied.partition("=")
        if not separator or not claim_text.strip() or not source.strip():
            raise KbError(f"{WHO}: --claim must be TEXT=SOURCE")
        if "\n" in claim_text or "\r" in claim_text:
            raise KbError(f"{WHO}: claim text must be one line")
        claims.append(question.Claim(claim_text.strip(), source.strip()))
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
    when: datetime | None = None,
) -> str:
    """Render, scan, publish, and commit the attributed question."""
    if when is None:
        try:
            when = dates.now(os.environ)
        except KbError as error:
            raise KbError(f"{WHO}: {error}") from error
    text = question.render(
        title,
        context,
        body,
        write.project(),
        observation.short_host(socket.gethostname()),
        when,
        target=target,
        claims=claims,
    )
    scanned, labels = (
        question.scan_text(title, context, body, target=target, claims=claims),
        question.scan_labels(target, claims),
    )
    return write.publish_and_commit(
        root,
        OPEN_QUESTIONS,
        text,
        scanned,
        when,
        f"Ask: {title}",
        WHO,
        wait,
        sys.platform,
        lambda findings: question.refusal_lines(findings, labels),
    )


def _preflight_secrets(arguments: GapArguments) -> None:
    """Reject sensitive supplied fields before using context or locator text as paths."""
    found = secrets.preflight_findings(
        WHO,
        question.scan_text(
            arguments.title,
            arguments.context,
            arguments.body,
            target=arguments.target,
            claims=arguments.claims,
        ),
    )
    if found:
        labels = question.scan_labels(arguments.target, arguments.claims)
        raise KbError("\n".join(question.refusal_lines(found, labels)))


def _require_context(root: Path, context: str) -> None:
    """Require the normalized context to exist inside the content repository."""
    resolved = areas.canonical_area(root, context)
    if resolved is None:
        raise KbError(f"{WHO}: context does not resolve under knowledge/ or sources/")
    target = root / resolved
    if not target.exists() or not target.resolve().is_relative_to(root.resolve()):
        raise KbError(f"{WHO}: context does not resolve under knowledge/ or sources/")
    if (
        target.is_dir()
        and resolved not in areas.AREAS
        and not corpus.markdown_files(root, resolved)
    ):
        raise KbError(f"{WHO}: context directory has no Markdown files: {context}")


def _target(root: Path, value: str) -> str:
    """Resolve a conflict target to a knowledge article and an existing heading slug."""
    locator = locators.parse_locator(value)
    if locator.fragment is None or not locator.fragment:
        raise KbError(f"{WHO}: --target must be ARTICLE#SLUG")
    path = corpus.resolve_path(root, locator.path, WHO)
    if path is None or not path.startswith("knowledge/") or not path.endswith(".md"):
        raise KbError(f"{WHO}: --target must name a Markdown article under knowledge/")
    document = corpus.read_document(root, path)
    if locator.fragment not in locators.heading_anchors(document).values():
        raise KbError(f"{WHO}: --target has no heading slug #{locator.fragment} in {path}")
    return f"{path}#{locator.fragment}"


def _claim_source(root: Path, claim: question.Claim) -> question.Claim:
    """Canonicalize a claim's source locator and require it to resolve now."""
    locator = locators.parse_locator(claim.source)
    path = corpus.resolve_path(root, locator.path, WHO)
    if path is None or not (
        path.startswith("sources/") or path.startswith("observations/archived/")
    ):
        raise KbError(f"{WHO}: claim source must name a source record or archived observation")
    if not path.endswith(".md"):
        raise KbError(f"{WHO}: claim source must name a Markdown record")
    document = corpus.read_document(root, path)
    if locator.fragment is not None and locators.select(document, locator.fragment) is None:
        raise KbError(f"{WHO}: claim source has no locator {claim.source}")
    return question.Claim(claim.text, f"{path}#{locator.fragment}" if locator.fragment else path)
