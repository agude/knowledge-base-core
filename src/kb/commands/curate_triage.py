"""kb curate triage: archive pending transcripts that curation skips, in one commit.

The rules live in kb.triage. This module plans which pending transcripts move, keeps those that
other files still need, moves the rest to the archive with their rule, commits the moves once,
and undoes them when the commit was not made. A process that stops before the commit leaves
moves that sync recovery restores.
"""

import os
import stat
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from kb import args, batch_write, config, corpus, lock, machine, model, transcript_scan, triage
from kb.args import Spec
from kb.commands import curate
from kb.commands import sync as sync_command
from kb.commands.curate import ARCHIVED, PENDING, WHO, QueueEntry
from kb.content_paths import fixed_directory
from kb.context import load
from kb.errors import KbError
from kb.platform import config_file

SPEC = Spec(
    usage="curate triage [--dry-run]",
    summary=(
        "Archive pending session transcripts that a triage rule matches, in one commit. "
        "delegated: the session has a parent, or this host's transcript shows that another "
        "agent started it. curation: this host's transcript shows the user invoked the curate "
        "skill. Every part of a matching session matches. A transcript that already "
        "has a triage field, that a curated document links to, or whose session a staying "
        "transcript names in forked_from stays. --dry-run lists the matches and changes nothing."
    ),
    switches=frozenset({"--dry-run"}),
)


@dataclass(frozen=True)
class TriagePlan:
    """The pending transcripts that triage archives, with their rules, and those it keeps."""

    chosen: tuple[tuple[QueueEntry, triage.Rule], ...]
    # Each kept filename, the rule it matches, and why it stays.
    kept: tuple[tuple[str, triage.Rule, str], ...]
    # Source transcripts that could not be read, as (session, reason), so no rule was applied
    # to them.
    unreadable: tuple[tuple[str, str], ...] = ()


def run(words: Sequence[str]) -> int:
    """Run kb curate triage and return its exit status."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if parsed.words or parsed.values:
        raise SPEC.usage_error()
    try:
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
    except lock.InvalidWait:
        raise SPEC.usage_error() from None
    try:
        context = load(os.environ, sys.platform, Path.home())
        root = context.root
        git_directory = lock.git_dir(root, WHO)
        if "--dry-run" in parsed.switches:
            plan = _triage_plan(root, store=False)
            _report_unreadable(plan)
            for entry, rule in plan.chosen:
                sys.stdout.write(f"{PENDING}/{entry.snapshot.filename}: {rule}\n")
            sys.stdout.write(f"Would triage: {len(plan.chosen)} session transcript(s)\n")
            sys.stdout.write(_kept_report(plan))
            return 1 if plan.unreadable else 0
        backend = lock.default_backend(sys.platform)
        with lock.write_lock(git_directory, wait, backend):
            host = machine.current_host()
            former_hosts = config.read_former_hosts(
                config_file(os.environ, sys.platform, Path.home())
            )
            sync_command.recover(root, git_directory, host, former_hosts=former_hosts)
            batch_write.require_clean_tree(root)
            curate.check_existing_batches(root)
            plan = _triage_plan(root, store=True)
            _report_unreadable(plan)
            if plan.chosen:
                _archive_triaged(root, git_directory, plan.chosen)
    except lock.LockBusy as busy:
        raise KbError(
            f"{WHO}: content repository is busy (waited {busy.waited}s for the lock)"
        ) from None
    except KbError as error:
        if str(error).startswith((f"{WHO}:", "Usage:")):
            raise
        raise KbError(f"{WHO}: {error}") from error
    except (OSError, RuntimeError, UnicodeError) as error:
        raise KbError(f"{WHO}: {error}") from error
    sys.stdout.write(_triage_summary(plan.chosen) + _kept_report(plan))
    return 1 if plan.unreadable else 0


def _triage_plan(root: Path, *, store: bool) -> TriagePlan:
    """Match each pending transcript against the triage rules, without changing git state.

    A parent session is in front matter, so that rule covers every host's transcripts. The
    other matches come from this host's transcripts, so each host triages its own sessions.
    store says whether the transcript cache is written; a dry run leaves it alone.
    """
    entries = curate.pending_entries(root)
    fronts = {entry.snapshot.filename: entry.document for entry in entries}
    local_rules, unreadable = _local_rules(root, store)
    rules: dict[str, triage.Rule] = {}
    for filename, front in fronts.items():
        rule = triage.from_front_matter(front)
        if rule is None and _is_untriaged_transcript(front):
            rule = local_rules.get((front.scalar("app"), front.scalar("session")))
        if rule is not None:
            rules[filename] = rule
    references = curate.inbound_references(root)
    kept: dict[str, str] = {}
    for filename in rules:
        links = references.get((root / PENDING / filename).resolve())
        if links:
            kept[filename] = (
                f"Linked from {_listed(sorted(set(links)), 'place')}; "
                "archiving it would break the link."
            )
    _keep_fork_owners(root, fronts, rules, kept)
    chosen = [
        (entry, rules[entry.snapshot.filename])
        for entry in entries
        if entry.snapshot.filename in rules and entry.snapshot.filename not in kept
    ]
    reasons = tuple((name, rules[name], reason) for name, reason in sorted(kept.items()))
    return TriagePlan(tuple(chosen), reasons, unreadable)


def _is_untriaged_transcript(front: model.Document) -> bool:
    return front.scalar("source") == triage.TRANSCRIPT and triage.FIELD not in front.front


def _local_rules(
    root: Path, store: bool
) -> tuple[dict[tuple[str | None, str | None], triage.Rule], tuple[tuple[str, str], ...]]:
    """The rule of each matching session on this host by (app, session), and those not read."""
    scanned = transcript_scan.scan_transcripts(os.environ, root, store=store)
    rules: dict[tuple[str | None, str | None], triage.Rule] = {}
    for candidate in scanned.candidates:
        rule = triage.for_session(candidate.session)
        if rule is not None:
            rules[(candidate.session.app, candidate.session.id)] = rule
    return rules, tuple((failure.session, failure.reason) for failure in scanned.failures)


def _keep_fork_owners(
    root: Path,
    fronts: Mapping[str, model.Document],
    rules: Mapping[str, triage.Rule],
    kept: dict[str, str],
) -> None:
    """Keep each matched transcript whose session a staying transcript names in forked_from.

    A transcript that names a session in forked_from left its opening messages, which it
    shares with that session, in that session's observation. The owner must stay wherever the
    naming transcript stays: in pending, kept in pending, or curated in the archive. A kept
    owner protects its own owner in turn. Each kept owner's reason names the observations that
    depend on it.
    """
    by_session: dict[str, list[str]] = {}
    for filename in rules:
        session = fronts[filename].scalar("session")
        if session:
            by_session.setdefault(session, []).append(filename)
    named_by: dict[str, list[str]] = {}
    staying = [
        (f"{PENDING}/{filename}", front)
        for filename, front in fronts.items()
        if filename not in rules or filename in kept
    ]
    staying.extend(_curated_archives(root))
    for label, front in staying:
        if owner := _forked_from(front):
            named_by.setdefault(owner, []).append(label)
    owners = list(named_by)
    held: dict[str, str] = {}
    while owners:
        session = owners.pop()
        for filename in by_session.get(session, ()):
            if filename in kept or filename in held:
                continue
            held[filename] = session
            if owner := _forked_from(fronts[filename]):
                named_by.setdefault(owner, []).append(f"{PENDING}/{filename}")
                owners.append(owner)
    for filename, session in held.items():
        dependents = sorted(named_by[session])
        verb = "leaves them out and names" if len(dependents) == 1 else "leave them out and name"
        kept[filename] = (
            f"Holds the opening messages of {_listed(dependents, 'observation')}, which {verb} "
            "this session in forked_from. Curation still needs to read them."
        )


def _listed(items: Sequence[str], noun: str) -> str:
    """The first item, and how many others there are."""
    others = len(items) - 1
    return items[0] if not others else f"{items[0]} and {others} other {noun}(s)"


def _forked_from(front: model.Document) -> str | None:
    if front.scalar("source") != triage.TRANSCRIPT:
        return None
    return front.scalar("forked_from") or None


def _curated_archives(root: Path) -> list[tuple[str, model.Document]]:
    """The front matter of the archived transcripts that curation read.

    Curation's archives carry curation_batch, and older ones have no triage field. A
    transcript restored to pending by hand keeps its triage field when curation archives it,
    so curation_batch decides. Only an archive that triage made, with triage and no
    curation_batch, is left out.
    """
    directory = fixed_directory(root, ARCHIVED, command=WHO, create=False, optional=True)
    if directory is None:
        return []
    documents: list[tuple[str, model.Document]] = []
    for path in sorted(directory.glob("*.md")):
        if path.is_symlink() or not path.is_file():
            continue
        front = model.parse_front_matter(path.name, corpus.strip_bom(path.read_text("utf-8")))
        if _is_untriaged_transcript(front) or (
            front.scalar("source") == triage.TRANSCRIPT and "curation_batch" in front.front
        ):
            documents.append((f"{ARCHIVED}/{path.name}", front))
    return documents


def _report_unreadable(plan: TriagePlan) -> None:
    for session, reason in plan.unreadable:
        sys.stderr.write(
            f"{WHO}: could not read transcript {session} ({reason}); a curation run or a "
            "delegated session in it cannot be detected, so its parts stay pending\n"
        )


def _kept_report(plan: TriagePlan) -> str:
    """The transcripts that match a rule but stay pending, each with its reason."""
    if not plan.kept:
        return ""
    lines = [f"Kept in pending: {len(plan.kept)} session transcript(s) that match a rule"]
    for filename, rule, reason in plan.kept:
        lines.extend((f"  {PENDING}/{filename} ({rule})", f"    {reason}"))
    return "\n".join(lines) + "\n"


def _triage_summary(chosen: Sequence[tuple[QueueEntry, triage.Rule]]) -> str:
    rules = Counter(rule for _, rule in chosen)
    lines = [f"Triaged: {len(chosen)} session transcript(s)"]
    lines.extend(f"  {rule}: {rules[rule]}" for rule in sorted(rules))
    return "\n".join(lines) + "\n"


def _archive_triaged(
    root: Path, git_directory: Path, chosen: Sequence[tuple[QueueEntry, triage.Rule]]
) -> None:
    """Move each chosen pending transcript to the archive with its rule, in one commit.

    On a failure before the commit exists, the worktree is restored. A process that stops
    before the commit leaves a move that recovery restores.
    """
    rendered = [(entry, _triaged_bytes(entry, rule)) for entry, rule in chosen]
    previous_head = batch_write.head_commit(root)
    published: list[str] = []
    removed: list[QueueEntry] = []
    try:
        for entry, content in rendered:
            filename = entry.snapshot.filename
            pending = root / PENDING / filename
            curate.publish_archive(
                root, git_directory, filename, content, stat.S_IMODE(pending.lstat().st_mode)
            )
            published.append(filename)
            pending.unlink()
            removed.append(entry)
        names = [entry.snapshot.filename for entry, _ in chosen]
        paths = [f"{PENDING}/{name}" for name in names] + [f"{ARCHIVED}/{name}" for name in names]
        batch_write.commit_set(
            root, git_directory, paths, "triage", lambda _: _triage_message(chosen)
        )
    except BaseException as error:
        _undo_triage(root, previous_head, published, removed, error)
        raise


def _triaged_bytes(entry: QueueEntry, rule: triage.Rule) -> bytes:
    """The pending file's bytes with its triage rule added to the front matter."""
    bom, text = corpus.split_bom(entry.snapshot.content.decode("utf-8"))
    try:
        edited = model.edit_front_matter(text, triage.FIELD, rule)
    except model.FrontMatterEditError as error:
        raise KbError(
            f"{WHO}: cannot triage {PENDING}/{entry.snapshot.filename}: {error}"
        ) from error
    return (bom + edited).encode("utf-8")


def _triage_message(chosen: Sequence[tuple[QueueEntry, triage.Rule]]) -> str:
    """The triage commit's message: a count, then the count for each rule."""
    rules = Counter(rule for _, rule in chosen)
    lines = [
        f"Triage: {len(chosen)} session transcript(s)",
        "",
        "Filed in observations/archived/ by triage rule; curation does not read them.",
        "",
        "Rules:",
        *(f"- {rule}: {rules[rule]}" for rule in sorted(rules)),
    ]
    return "\n".join(lines) + "\n"


def _undo_triage(
    root: Path,
    previous_head: str,
    published: Sequence[str],
    removed: Sequence[QueueEntry],
    error: BaseException,
) -> None:
    """Restore the pending files and remove the new archives when no commit was made."""
    try:
        if batch_write.head_commit(root) != previous_head:
            return
        for entry in removed:
            pending = root / PENDING / entry.snapshot.filename
            pending.write_bytes(entry.snapshot.content)
            pending.chmod(stat.S_IMODE((root / ARCHIVED / entry.snapshot.filename).stat().st_mode))
        for filename in published:
            (root / ARCHIVED / filename).unlink(missing_ok=True)
    except (OSError, KbError) as cleanup:
        raise KbError(
            f"{WHO}: cannot undo triage: {cleanup}; inspect Git status; original failure: {error}"
        ) from error
