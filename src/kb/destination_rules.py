"""Destination rules: the articles and sections that a completed observation's fact went to.

The curate command resolves a caller's locators here, finds a recorded destination again after
its article was edited, and checks that the batch changed an incorporated article. Nothing here
writes. The manifest's shape and transitions are in kb.curation.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import cast

from kb import corpus, curation, git, locators, snapshot
from kb.errors import KbError

WHO = "curate"


def requested(
    root: Path,
    words: Sequence[str],
    disposition: curation.Disposition,
    reason: str | None,
) -> tuple[curation.Destination, ...]:
    """Resolve, canonicalize, and validate a caller's outcome destinations."""
    if disposition == "ephemeral":
        if words:
            raise KbError(f"{WHO}: ephemeral outcome does not accept destinations")
        if reason is None or not reason.strip() or "\n" in reason or "\r" in reason:
            raise KbError(f"{WHO}: ephemeral outcome needs a nonempty single-line --reason")
        return ()
    if reason is not None:
        raise KbError(f"{WHO}: --reason is only valid for an ephemeral outcome")
    if not words:
        raise KbError(f"{WHO}: {disposition} outcome needs at least one knowledge destination")

    destinations: list[curation.Destination] = []
    seen: set[str] = set()
    for word in words:
        locator = locators.parse_locator(word)
        relpath = corpus.resolve_path(root, locator.path, WHO)
        if relpath is None:
            raise KbError(f"{WHO}: no such destination: {word}")
        if not relpath.startswith("knowledge/") or not relpath.endswith(".md"):
            raise KbError(f"{WHO}: destination must resolve under knowledge/: {relpath}")
        path = root / relpath
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            raise KbError(f"{WHO}: destination must name a contained Markdown file: {relpath}")
        document = corpus.read_document(root, relpath)
        fragment = locator.fragment
        heading: str | None = None
        if fragment is not None:
            selection = locators.select(document, fragment)
            if selection is None:
                available = [f"  {item}" for item in locators.outline(document)]
                raise KbError(
                    "\n".join(
                        [f"{WHO}: {relpath} has no section {fragment}. Its locators:", *available]
                    )
                )
            heading = selection.heading
        if disposition == "duplicate" and (
            fragment is None or locators.NUMBERED.fullmatch(fragment) is None
        ):
            raise KbError(f"{WHO}: duplicate destinations must name numbered sections")
        canonical = relpath if fragment is None else f"{relpath}#{fragment}"
        if canonical in seen:
            continue
        seen.add(canonical)
        destinations.append(curation.Destination(canonical, heading))
    return tuple(destinations)


def renumbered(root: Path, member: curation.Member) -> tuple[curation.Destination, ...] | None:
    """Destinations re-resolved by recorded heading, or None when one cannot be found once."""
    result: list[curation.Destination] = []
    for destination in member.destinations:
        locator = locators.parse_locator(destination.locator)
        fragment = locator.fragment
        if fragment is None or locators.NUMBERED.fullmatch(fragment) is None:
            current = requested(
                root, [destination.locator], cast(curation.Disposition, member.disposition), None
            )
            if current != (destination,):
                return None
            result.append(destination)
            continue
        if not (root / locator.path).is_file():
            return None
        document = corpus.read_document(root, locator.path)
        level = 2 if "." not in fragment else 3
        matches = [
            item
            for item in document.sections
            if item.heading == destination.heading and item.level == level
        ]
        if len(matches) != 1:
            return None
        result.append(curation.Destination(f"{locator.path}#{matches[0].key}", destination.heading))
    return tuple(result)


def require_changed(
    root: Path,
    batch: curation.Batch,
    destinations: Sequence[curation.Destination],
    remedy: str,
) -> None:
    """Refuse an incorporated outcome whose destination article the batch has not changed.

    An incorporated fact was written in this batch, so each destination article differs from
    the batch's base commit. A fact the article already held is a duplicate instead. A batch
    from before base commits were recorded is not checked. remedy ends the error message.
    """
    if batch.base_commit is None:
        return
    for relpath in _articles(destinations):
        if not _changed_since(root, batch.base_commit, relpath):
            raise _unchanged_error(relpath, remedy)


def require_published(root: Path, batch: curation.Batch, proposed: snapshot.GitFiles) -> None:
    """Refuse a commit whose message would name a destination that its tree does not support.

    proposed holds the files of the commit. Every destination article must be one of them, and
    an incorporated article must differ there from the batch's base commit. The worktree cannot
    answer this, because it also holds files that Git ignores.
    """
    for member in batch.members:
        if member.status != "complete":
            continue
        for relpath in _articles(member.destinations):
            if relpath not in proposed.files:
                raise KbError(
                    f"{WHO}: {relpath} is a destination of {member.filename}, but the commit "
                    f"does not contain it; check whether Git ignores it, or "
                    f"{amend_remedy(batch, member)}"
                )
            if member.disposition != "incorporated" or batch.base_commit is None:
                continue
            if _base_content(root, batch.base_commit, relpath) == proposed.files[relpath][1]:
                raise _unchanged_error(relpath, amend_remedy(batch, member))


def amend_remedy(batch: curation.Batch, member: curation.Member) -> str:
    """The instruction that corrects a completed member's destinations."""
    return f"correct it with: kb curate amend {batch.id} {member.filename} LOCATOR..."


def _articles(destinations: Sequence[curation.Destination]) -> list[str]:
    """The distinct article paths that destinations name, sorted."""
    return sorted({item.locator.split("#", 1)[0] for item in destinations})


def _unchanged_error(relpath: str, remedy: str) -> KbError:
    return KbError(f"{WHO}: {relpath} is unchanged since the batch started; {remedy}")


def _changed_since(root: Path, base: str, relpath: str) -> bool:
    """Whether the worktree copy of relpath differs from base, or base lacks it.

    Raises KbError when Git cannot answer, as when base is unavailable.
    """
    if _base_blob(root, base, relpath) is None:
        return True
    result = git.run(root, "--literal-pathspecs", "diff", "--quiet", base, "--", relpath)
    if result.returncode not in (0, 1):
        raise _comparison_error(relpath, result.stderr)
    return result.returncode == 1


def _base_blob(root: Path, base: str, relpath: str) -> str | None:
    """The object ID of relpath in base, or None when Git reports that base has no such path."""
    listing = git.run(root, "--literal-pathspecs", "ls-tree", "-z", base, "--", relpath)
    if listing.returncode != 0:
        raise _comparison_error(relpath, listing.stderr)
    if not listing.stdout:
        return None
    metadata, _, _name = listing.stdout.partition("\t")
    return metadata.split()[2]


def _base_content(root: Path, base: str, relpath: str) -> bytes | None:
    """The bytes of relpath in base, or None when base has no such path."""
    blob = _base_blob(root, base, relpath)
    if blob is None:
        return None
    content = git.run_bytes(root, "cat-file", "blob", blob)
    if content.returncode != 0:
        raise _comparison_error(relpath, content.stderr.decode("utf-8", errors="replace"))
    return content.stdout


def _comparison_error(relpath: str, detail: str) -> KbError:
    return KbError(f"{WHO}: cannot compare {relpath} with the batch base: {detail.strip()}")
