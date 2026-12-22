"""Destination rules: the articles and sections that a completed observation's fact went to.

The curate command resolves a caller's locators here, finds a recorded destination again after
its article was edited, and checks that the batch changed an incorporated article. Nothing here
writes. The manifest's shape and transitions are in kb.curation.
"""

from collections.abc import Collection, Sequence
from pathlib import Path

from kb import corpus, curation, git, locators, model, snapshot
from kb.errors import KbError

WHO = "curate"


def requested(
    root: Path,
    words: Sequence[str],
    disposition: curation.Disposition,
    reason: str | None,
) -> tuple[curation.Destination, ...]:
    """Resolve, canonicalize, and validate a caller's outcome destinations."""
    if disposition == "extracted":
        if words or reason is not None:
            raise KbError("curate: extracted outcomes use the saved draft only")
        return ()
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
        relpath = _article_path(root, locator.path)
        if relpath is None:
            raise KbError(f"{WHO}: no such destination: {word}")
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


def _article_path(root: Path, path: str) -> str | None:
    """The content-relative article that path names, or None when nothing has that name.

    Raises KbError for a path that is not a Markdown file contained in knowledge/.
    """
    relpath = corpus.resolve_path(root, path, WHO)
    if relpath is None:
        return None
    if not relpath.startswith("knowledge/") or not relpath.endswith(".md"):
        raise KbError(f"{WHO}: destination must resolve under knowledge/: {relpath}")
    target = root / relpath
    if not target.is_file() or not target.resolve().is_relative_to(root.resolve()):
        raise KbError(f"{WHO}: destination must name a contained Markdown file: {relpath}")
    return relpath


def resolve_recorded(
    root: Path, batch: curation.Batch, member: curation.Member
) -> tuple[curation.Destination, ...]:
    """Find each recorded destination in its article as the article is now.

    A locator that still names the recorded heading is kept. Otherwise the one section at the
    same level with that heading takes its place. Raises KbError when an article is missing, or
    when a heading is lost or ambiguous.
    """
    resolved: list[curation.Destination] = []
    for destination in member.destinations:
        path = locators.parse_locator(destination.locator).path
        if _article_path(root, path) != path:
            raise KbError(
                f"{WHO}: no such destination: {destination.locator}; {amend_remedy(batch, member)}"
            )
        current = _find_heading(corpus.read_document(root, path), destination)
        if current is None or current in resolved:
            raise KbError(
                f"{WHO}: a destination heading changed for {member.filename}; "
                f"{amend_remedy(batch, member)}"
            )
        resolved.append(current)
    return tuple(resolved)


def _find_heading(
    document: model.Document, destination: curation.Destination
) -> curation.Destination | None:
    """The destination under its current number, or None when its heading is not found once."""
    if _names_heading(document, destination):
        return destination
    fragment = locators.parse_locator(destination.locator).fragment
    if fragment is None or locators.NUMBERED.fullmatch(fragment) is None:
        return None
    level = 3 if "." in fragment else 2
    matches = [
        section
        for section in document.sections
        if section.heading == destination.heading and section.level == level
    ]
    if len(matches) != 1:
        return None
    return curation.Destination(f"{document.path}#{matches[0].key}", destination.heading)


def _names_heading(document: model.Document, destination: curation.Destination) -> bool:
    """Whether the locator selects the recorded heading. A whole article has no heading."""
    fragment = locators.parse_locator(destination.locator).fragment
    if fragment is None:
        return True
    selection = locators.select(document, fragment)
    return selection is not None and selection.heading == destination.heading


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


def require_incorporated(root: Path, batch: curation.Batch) -> None:
    """Apply require_changed to every incorporated member, comparing each article once."""
    changed: set[str] = set()
    for member in batch.members:
        if member.disposition != "incorporated":
            continue
        unchecked = [item for item in member.destinations if _article(item) not in changed]
        remedy = f"write the fact with kb edit, or {amend_remedy(batch, member)}"
        require_changed(root, batch, unchecked, remedy)
        changed.update(_articles(unchecked))


def require_present(batch: curation.Batch, paths: Collection[str]) -> None:
    """Refuse a destination article that is not among the paths of the proposed commit.

    The worktree cannot answer this, because it also holds files that Git ignores.
    """
    for member in batch.members:
        for relpath in _articles(member.destinations):
            if relpath not in paths:
                raise KbError(
                    f"{WHO}: {relpath} is a destination of {member.filename}, but the commit "
                    f"does not contain it; check whether Git ignores it, or "
                    f"{amend_remedy(batch, member)}"
                )


def require_published(root: Path, batch: curation.Batch, proposed: snapshot.GitFiles) -> None:
    """Refuse a commit whose message would name a destination that its tree does not support.

    proposed holds the files of the commit, which Git filters can make differ from the worktree.
    Every destination article must be one of them and hold the recorded heading, and an
    incorporated article must differ there from the batch's base commit.
    """
    require_present(batch, proposed.files)
    documents: dict[str, model.Document] = {}
    changed: set[str] = set()
    for member in batch.members:
        for destination in member.destinations:
            relpath = _article(destination)
            content = proposed.files[relpath][1]
            if relpath not in documents:
                documents[relpath] = model.parse(relpath, corpus.decode_text(content))
            if not _names_heading(documents[relpath], destination):
                raise KbError(
                    f"{WHO}: the commit would not hold {destination.locator} under the heading "
                    f'"{destination.heading}"; check the Git filters for {relpath}, or '
                    f"{amend_remedy(batch, member)}"
                )
            if member.disposition != "incorporated" or relpath in changed:
                continue
            if batch.base_commit is None:
                continue
            if _base_content(root, batch.base_commit, relpath) == content:
                raise _unchanged_error(relpath, amend_remedy(batch, member))
            changed.add(relpath)


def amend_remedy(batch: curation.Batch, member: curation.Member) -> str:
    """The instruction that corrects a completed member's destinations."""
    return f"correct it with: kb curate amend {batch.id} {member.filename} LOCATOR..."


def _articles(destinations: Sequence[curation.Destination]) -> list[str]:
    """The distinct article paths that destinations name, sorted."""
    return sorted({_article(item) for item in destinations})


def _article(destination: curation.Destination) -> str:
    return locators.parse_locator(destination.locator).path


def _unchanged_error(relpath: str, remedy: str) -> KbError:
    return KbError(f"{WHO}: {relpath} is unchanged since the batch started; {remedy}")


def _changed_since(root: Path, base: str, relpath: str) -> bool:
    """Whether Git would store other bytes for relpath than base holds, or base lacks it.

    A new file mode or line ending alone is not a change. Raises KbError when Git cannot answer,
    as when base is unavailable.
    """
    blob = _base_blob(root, base, relpath)
    if blob is None:
        return True
    hashed = git.run(root, "hash-object", "--", relpath)
    if hashed.returncode != 0:
        raise _comparison_error(relpath, hashed.stderr)
    if hashed.stdout.strip() == blob:
        return False
    # hash-object always normalizes line endings under core.autocrlf, but Git keeps CRLF in a file
    # that it already stores with CRLF. Only diff and add know that, so a different hash is checked.
    result = git.run(
        root,
        "--literal-pathspecs",
        "-c",
        "core.fileMode=false",
        "diff",
        "--quiet",
        base,
        "--",
        relpath,
    )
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


def check_section(
    root: Path,
    batch: curation.Batch,
    destination: curation.Destination,
    content: snapshot.Content,
    *,
    incorporated: bool,
) -> None:
    """Compare the intended section, even when a sibling changed its number."""
    parsed = locators.parse_locator(destination.locator)
    if not parsed.fragment or (
        parsed.fragment != "top" and not locators.NUMBERED.fullmatch(parsed.fragment)
    ):
        raise KbError("curate: fact destination needs a numbered section or #top")
    if not content.is_file(parsed.path):
        raise KbError("curate: missing fact destination")
    current = model.parse(parsed.path, content.read_bytes(parsed.path).decode("utf-8-sig"))
    resolved = _find_heading(current, destination)
    if resolved is None:
        raise KbError("curate: missing or ambiguous fact heading")
    if not incorporated or not batch.base_commit:
        return
    original = _base_content(root, batch.base_commit, parsed.path)
    if original is None:
        return
    prior = model.parse(parsed.path, original.decode("utf-8-sig"))
    previous = _find_heading(prior, destination)
    if parsed.fragment == "top":
        unchanged = prior.top_lines() == current.top_lines()
    elif previous is None:
        if any(section.heading == destination.heading for section in prior.sections):
            raise KbError("curate: ambiguous original section")
        return
    else:
        old = locators.select(prior, previous.locator.split("#", 1)[1])
        new = locators.select(current, resolved.locator.split("#", 1)[1])
        assert old and new
        unchanged = old.lines == new.lines
    if unchanged:
        raise KbError(
            f"curate: destination section is unchanged since the batch started at {destination.locator}"
        )
