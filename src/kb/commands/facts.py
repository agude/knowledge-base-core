"""List and accept deliveries without writing to the receiving repository."""

import os
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path, PurePosixPath

from kb import args, batch_write, destination_rules, facts, git, lock, snapshot
from kb.context import Context, load
from kb.errors import KbError

SPEC = args.Spec(
    usage="facts {list [--here],search TERM...,read ID,settle ID --outcome OUTCOME --destination REF [--commit SHA]}",
    summary="List open deliveries, search open and archived facts, read private evidence or record a verified delivery. No external writes.",
    switches=frozenset({"--here"}),
    valued=frozenset({"--outcome", "--destination", "--commit"}),
)


def run(words: Sequence[str]) -> int:
    parsed = args.parse(SPEC, words)
    if parsed.help or not words:
        sys.stdout.write(SPEC.help_text())
        return 0
    try:
        context = load(os.environ, sys.platform, Path.home())
        if parsed.words == ["list"] and not parsed.values:
            _list(context.root, "--here" in parsed.switches)
        elif parsed.words[:1] == ["search"] and not parsed.values and not parsed.switches:
            _search(context.root, parsed.words[1:])
        elif len(parsed.words) == 2 and not parsed.switches:
            action, word = parsed.words
            if action == "read" and not parsed.values:
                _read(context.root, word)
            elif action == "settle":
                directory = lock.git_dir(context.root, "facts")
                wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
                with lock.write_lock(directory, wait, lock.default_backend(sys.platform)):
                    batch_write.scan_completion_text(
                        directory, list(parsed.values.values()), None, who="facts"
                    )
                    _settle(context, directory, word, parsed.values)
            else:
                raise SPEC.usage_error()
        else:
            raise SPEC.usage_error()
    except (ValueError, OSError, lock.LockBusy, lock.InvalidWait) as error:
        raise KbError(f"facts: {error}") from error
    return 0


def _search(root: Path, words: Sequence[str]) -> None:
    terms = " ".join(words).casefold().split()
    if not terms:
        raise SPEC.usage_error()
    for folder in (facts.OPEN, facts.ARCHIVED):
        for fact in facts.records(root, folder):
            text = " ".join(
                ("fact:" + fact.id, fact.target, fact.claim, fact.heading, fact.destination)
            ).casefold()
            if all(term in text for term in terms):
                sys.stdout.write(
                    f"fact:{fact.id} | {fact.outcome or 'open'} | {fact.target} | {fact.claim.splitlines()[0]}\n"
                )


def _read(root: Path, word: str) -> None:
    fact = facts.read(root, word)
    if fact.outcome:
        successors = [
            item.id
            for folder in (facts.OPEN, facts.ARCHIVED)
            for item in facts.records(root, folder)
            if item.supersedes == fact.id
        ]
        if len(successors) > 1:
            raise KbError(f"facts: competing successors for {fact.id}")
        if successors:
            sys.stdout.write(f"Superseded by fact:{successors[0]}\n")
    sys.stdout.write(fact.render())


def _list(root: Path, here: bool) -> None:
    owner = facts.origin(Path.cwd()) if here else None
    if here and not owner:
        sys.stdout.write("No recognized origin. See unresolved targets with kb facts list.\n")
        return
    found = False
    for fact in facts.records(root, facts.OPEN):
        if owner and owner != facts.normalize_target(fact.target):
            continue
        found = True
        label = "unresolved target " if fact.target.startswith("local:") else ""
        title = fact.claim.splitlines()[0]
        sys.stdout.write(f"fact:{fact.id} | {fact.created} | {label}{fact.target} | {title}\n")

    if owner and not found:
        sys.stdout.write(f"No open deliveries for {owner}\n")


def _verify_receipt(root: Path, fact: facts.Fact) -> None:
    if fact.outcome not in {"incorporated", "duplicate", "filed"}:
        raise KbError("facts: only incorporated, duplicate and filed are delivery outcomes")
    if fact.target.startswith("repo:") and facts.origin(Path.cwd()) != facts.normalize_target(
        fact.target
    ):
        raise KbError("facts: this origin does not own the delivery")
    if fact.target == "wiki" and not fact.destination.startswith("fact:"):
        if fact.outcome != "duplicate":
            raise KbError("facts: incorporate wiki claims during curation")
        destination = destination_rules.requested(root, [fact.destination], "duplicate", None)[0]
        article = destination.locator.split("#", 1)[0]
        if git.run(
            root, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", article
        ).returncode:
            raise KbError("facts: wiki destination must be committed")
        return
    if fact.outcome == "filed" or fact.destination.startswith("fact:"):
        return
    path = PurePosixPath(fact.destination.split("#", 1)[0])
    if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in str(path):
        raise KbError("facts: supply a relative path")
    if fact.target.startswith(("repo:", "local:")):
        if (
            not fact.commit
            or git.run(Path.cwd(), "cat-file", "-t", fact.commit).stdout.strip() != "commit"
            or git.run(Path.cwd(), "cat-file", "-t", f"{fact.commit}:{path}").stdout.strip()
            != "blob"
        ):
            raise KbError("facts: cannot verify the file at the supplied commit")
    elif fact.target.startswith("skill:"):
        skill = fact.target.removeprefix("skill:")
        file = Path(path)
        if file.name != "SKILL.md" or file.resolve().parent.name != skill or not file.is_file():
            raise KbError(f"facts: expected {skill}/SKILL.md")
        header = file.read_text(encoding="utf-8").split("---", 2)
        if len(header) != 3 or header[0] or f"name: {skill}" not in header[1].splitlines():
            raise KbError("facts: skill name does not match delivery")
    elif not Path(path).is_file():
        raise KbError("facts: missing delivery file")


def dismiss(words: Sequence[str]) -> int:
    spec = args.Spec(
        usage="curate dismiss ID --reason TEXT",
        summary="Close an incorrect or obsolete open claim.",
        valued=frozenset({"--reason"}),
    )
    parsed = args.parse(spec, words)
    if parsed.help:
        sys.stdout.write(spec.help_text())
        return 0
    if len(parsed.words) != 1 or not parsed.values.get("--reason", "").strip():
        raise spec.usage_error()
    try:
        context = load(os.environ, sys.platform, Path.home())
        directory = lock.git_dir(context.root, "curate")
        wait = lock.parse_wait(os.environ.get("KB_LOCK_WAIT"))
        with lock.write_lock(directory, wait, lock.default_backend(sys.platform)):
            batch_write.scan_completion_text(directory, [], parsed.values["--reason"])
            _settle(context, directory, parsed.words[0], parsed.values | {"--outcome": "dismissed"})
    except (ValueError, OSError, lock.LockBusy, lock.InvalidWait) as error:
        raise KbError(f"curate: {error}") from error
    return 0


def _resume(root: Path, settled: facts.Fact) -> facts.Fact:
    """Restore only the exact interrupted move, including a fully staged pair."""
    old = settled.original()
    source = root / old.path
    target = root / settled.path
    if not target.exists():
        batch_write.require_clean_tree(root, who="facts")
        return settled
    batch_write.require_clean_tree(root, (old.path, settled.path), who="facts")
    saved = facts.read_path(root, settled.path)
    if replace(settled, settled=saved.settled) != saved:
        raise KbError(
            f"facts: {settled.path} differs from requested settlement, inspect git status"
        )
    if source.is_symlink() or (source.exists() and facts.read_path(root, old.path) != old):
        raise KbError(f"facts: changed open record {old.path}")
    if git.run(root, "diff", "--cached", "--quiet").returncode:
        staged = snapshot.read_index(root)
        if old.path in staged.files or staged.files.get(saved.path) != (
            "100644",
            saved.render().encode(),
        ):
            raise KbError("facts: unexpected staged settlement, inspect git status")
        if git.run(
            root, "restore", "--staged", "--", old.path, saved.path, optional_locks=False
        ).returncode:
            raise KbError("facts: cannot unstage interrupted settlement")
    return saved


def _settle(context: Context, directory: Path, word: str, values: dict[str, str]) -> None:
    root = context.root
    if batch_write.has_open_batch(root, who="facts"):
        raise KbError("facts: finish the open curation batch before settlement")
    name = facts.identifier(word)
    prior = git.run(root, "show", f"HEAD:./{facts.OPEN}/{name}.md")
    if prior.returncode:
        if facts.read(root, word).outcome:
            raise KbError("facts: already settled")
        raise KbError("facts: open fact must be committed")
    original = facts.parse(prior.stdout)
    if original.id != name or original.outcome:
        raise KbError(f"facts: invalid open record {name}")
    settled = replace(
        original,
        outcome=values.get("--outcome", ""),
        destination=values.get("--destination", ""),
        commit=values.get("--commit", ""),
        settled=context.today.isoformat(),
        reason=values.get("--reason", ""),
    )
    settled.validate()
    if "--reason" not in values:
        _verify_receipt(root, settled)
    settled = _resume(root, settled)
    all_facts = [*facts.records(root, facts.OPEN), *facts.records(root, facts.ARCHIVED)]
    facts.validate_graph([settled, *(f for f in all_facts if f.id != original.id)])
    previous = batch_write.head_commit(root, who="facts")
    source = root / original.path
    target = root / settled.path
    data = original.render().encode()
    if git.run(root, "ls-files", "--error-unmatch", "--", original.path).returncode:
        raise KbError("facts: open fact must be committed")

    def message(_changes: object) -> str:
        staged = snapshot.read_index(root)
        if (
            original.path in staged.files
            or staged.read_bytes(settled.path).decode() != settled.render()
        ):
            raise KbError("facts: staged settlement differs from intended record")
        return f"Settle fact {original.id} as {settled.outcome}"

    facts.publish(root, directory, settled)
    try:
        source.unlink(missing_ok=True)
        batch_write.commit_set(
            root, directory, [original.path, settled.path], "settlement", message, who="facts"
        )
    except BaseException:
        # Only restore our own files when both HEAD and the index prove no commit.
        if (
            batch_write.head_commit(root, who="facts") == previous
            and git.run(root, "diff", "--cached", "--quiet").returncode == 0
        ):
            if not source.exists():
                with source.open("xb") as stream:
                    stream.write(data)
            if source.read_bytes() == data and facts.read_path(root, settled.path) == settled:
                target.unlink()
        raise
    sys.stdout.write(f"Settled fact:{settled.id} -> {settled.path}\n")
