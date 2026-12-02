"""kb propose: queue a proposed change to a file outside the content repository."""

import os
import socket
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from kb import args, dates, lint, lock, model, observation, proposal, question, snapshot, write
from kb.args import Spec
from kb.content_paths import fixed_directory
from kb.context import load
from kb.errors import KbError

WHO = "propose"
OPEN_QUESTIONS = "questions/open"
SPEC = Spec(
    usage="propose --title TITLE --target PATH --body TEXT",
    summary=(
        "Queue a proposal for a file outside the content repository and commit the question. "
        "PATH is absolute, ~/relative, or REPO:PATH with an absolute or ~/ repository root. "
        "The body is TEXT, or standard input when TEXT is -."
    ),
    valued=frozenset({"--title", "--target", "--body"}),
)


@dataclass(frozen=True)
class ProposalArguments:
    title: str
    target: str
    body: str


def run(words: Sequence[str]) -> int:
    """Run kb propose, then print the committed proposal's path."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if parsed.words:
        raise SPEC.usage_error()
    arguments = _arguments(parsed.values)
    wait = _wait()
    try:
        root = load(os.environ, sys.platform, Path.home()).root
        proposal.validate_target(arguments.target, root)
        when = dates.now(os.environ)
        fixed_directory(root, OPEN_QUESTIONS, command=WHO, create=False, optional=True)
        name = _record(root, arguments, wait, when)
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except proposal.InvalidTarget as error:
        raise KbError(f"{WHO}: {error}") from None
    except KbError as error:
        if str(error).startswith((WHO + ":", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(f"Wrote: {OPEN_QUESTIONS}/{name}\n")
    return 0


def _arguments(values: Mapping[str, str]) -> ProposalArguments:
    """Validate supplied proposal text before resolving the repository or taking its lock."""
    title = values.get("--title")
    target = values.get("--target")
    supplied_body = values.get("--body")
    if title is None or target is None or supplied_body is None:
        raise SPEC.usage_error()
    body = _read_stdin() if supplied_body == "-" else supplied_body
    try:
        observation.check_title(title)
        observation.check_body(body)
    except observation.InvalidArgument:
        raise SPEC.usage_error() from None
    return ProposalArguments(title, target, body)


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


def _record(root: Path, arguments: ProposalArguments, wait: int, when: datetime) -> str:
    """Scan, validate, publish, and commit one proposal question."""
    scanned = question.scan_text(arguments.title, None, arguments.body, target=arguments.target)
    labels = question.scan_labels(arguments.target, (), has_context=False)

    def prepare() -> str:
        content = snapshot.read_index(root, lazy=True)
        try:
            proposal.validate_target(arguments.target, content.root)
        except proposal.InvalidTarget as error:
            raise KbError(f"{WHO}: {error}") from None
        text = question.render(
            arguments.title,
            None,
            arguments.body,
            write.project(),
            observation.short_host(socket.gethostname()),
            when,
            target=arguments.target,
            proposal=True,
        )
        document = model.parse_front_matter(f"{OPEN_QUESTIONS}/new.md", text)
        findings = lint.question_document_findings(document, content=content)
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
        f"Propose: {arguments.title}",
        WHO,
        wait,
        sys.platform,
        lambda findings: question.refusal_lines(findings, labels, command=WHO),
    )
