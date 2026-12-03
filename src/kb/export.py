"""Build a deterministic, publishable Markdown tree from the curated content areas."""

import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from kb import corpus, git, links, lint, locators, model, observation, publish, question, sections
from kb.errors import KbError

AREAS = ("knowledge", "sources")
RECENT_LIMIT = 100
_LOG_FORMAT = "%x1e%H%x00%cs%x00%s%x00"
EXPORT_MARKER = ".kb-export"
LEGACY_EXPORT_MARKER = "kb export tree\n"
_MARKDOWN_SPECIAL = frozenset("\\`*_[]#|~!")


@dataclass(frozen=True)
class Change:
    """One Markdown page changed by a commit."""

    path: str
    deleted: bool


@dataclass(frozen=True)
class RecentCommit:
    """One commit and its changed Markdown pages."""

    date: str
    subject: str
    pages: tuple[Change, ...]


@dataclass(frozen=True)
class Conflict:
    """One open conflict question and its claims."""

    path: str
    title: str
    target: str | None
    claims: tuple[question.Claim, ...]
    malformed: str | None = None


def build(
    destination: Path,
    root: Path,
    git_directory: Path | None,
    *,
    force: bool,
    protected_roots: tuple[Path, ...] = (),
    commit_id: str | None = None,
) -> None:
    """Export curated pages and generated indexes, conflict notices, and recent changes."""
    destination = destination.expanduser()
    content_root = root.resolve()
    if not content_root.is_dir():
        raise KbError(f"kb export: content root is not a directory: {root}")

    resolved_git_directory = _git_directory(content_root, git_directory)
    common_git_directory = _git_common_directory(content_root, resolved_git_directory)
    if commit_id is not None:
        commit_id = _resolve_commit(resolved_git_directory, commit_id)
    if destination.is_symlink():
        raise KbError(f"kb export: output directory must not be a symlink: {destination}")
    output = destination.resolve()
    _validate_destination(
        output,
        content_root,
        resolved_git_directory,
        (common_git_directory, *protected_roots),
    )
    try:
        _validate_existing_output(output, force)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="kb-export-", dir=output.parent) as temporary:
            staging = Path(temporary) / "tree"
            staging.mkdir()
            skipped_paths: list[tuple[str, str]] = []
            documents = _copy_content(content_root, staging, skipped_paths)
            conflicts = _open_conflicts(content_root, skipped_paths)
            for conflict in conflicts:
                if conflict.malformed is not None:
                    sys.stderr.write(
                        f"kb export: malformed conflict question {conflict.path}: "
                        f"{conflict.malformed}\n"
                    )
            _write_conflict_notices(staging, documents, conflicts)
            _write_indexes(staging, documents)
            changes = _recent_changes(
                content_root,
                resolved_git_directory,
                documents,
                commit_id=commit_id,
            )
            _write_text(staging / "recent.md", _recent_page(changes, documents))
            _write_text(staging / "disputed.md", _disputed_page(conflicts, documents))
            _write_text(
                staging / EXPORT_MARKER, json.dumps(_inventory(staging), sort_keys=True) + "\n"
            )
            _replace_output(staging, output, force=force)
            for path, reason in sorted(set(skipped_paths)):
                sys.stderr.write(f"kb export: skipped symlink: {path} ({reason})\n")
    except KbError:
        raise
    except (OSError, RuntimeError, UnicodeError, ValueError) as error:
        raise KbError(f"kb export: {error}") from error


def _git_directory(root: Path, supplied: Path | None) -> Path:
    """Resolve the Git directory without inspecting root when the caller supplied one."""
    if supplied is not None:
        result = supplied.expanduser().resolve()
        if not result.is_dir():
            raise KbError(f"kb export: Git directory is not a directory: {supplied}")
        return result
    git_result = git.run(root, "rev-parse", "--absolute-git-dir", optional_locks=False)
    if git_result.returncode != 0:
        message = git_result.stderr.strip() or "Git command failed"
        raise KbError(f"kb export: {message}")
    git_directory = git_result.stdout.strip()
    if not git_directory:
        raise KbError(f"kb export: cannot find the Git directory for {root}")
    return Path(git_directory).resolve()


def _git_common_directory(root: Path, git_directory: Path) -> Path:
    """Resolve the shared Git directory, including the common directory of a worktree."""
    result = git.run(
        root,
        f"--git-dir={git_directory}",
        "rev-parse",
        "--git-common-dir",
        optional_locks=False,
    )
    if result.returncode != 0:
        message = result.stderr.strip() or "Git command failed"
        raise KbError(f"kb export: {message}")
    common_directory = result.stdout.strip()
    if not common_directory:
        raise KbError(f"kb export: cannot find the common Git directory for {root}")
    path = Path(common_directory)
    return (path if path.is_absolute() else root / path).resolve()


def _resolve_commit(git_directory: Path, commit_id: str) -> str:
    """Require an explicit full commit SHA for a reproducible export."""
    if len(commit_id) not in {40, 64} or any(
        character not in "0123456789abcdefABCDEF" for character in commit_id
    ):
        raise KbError("kb export: --commit requires a full Git commit SHA")
    result = git.run(
        git_directory,
        "--git-dir",
        str(git_directory),
        "rev-parse",
        "--verify",
        "--end-of-options",
        f"{commit_id}^{{commit}}",
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise KbError(f"kb export: cannot read commit {commit_id}")
    return result.stdout.strip()


def _validate_destination(
    output: Path,
    root: Path,
    git_directory: Path,
    protected_roots: tuple[Path, ...] = (),
) -> None:
    """Refuse output paths that can replace or overlap protected directories."""
    resolved_home = Path.home().resolve()
    if resolved_home.is_relative_to(output):
        raise KbError(
            f"kb export: output directory overlaps a protected directory: {resolved_home}"
        )
    for protected in (root, git_directory, *protected_roots):
        resolved = protected.resolve()
        if _overlaps(output, resolved):
            raise KbError(f"kb export: output directory overlaps a protected directory: {resolved}")


def _overlaps(left: Path, right: Path) -> bool:
    """Whether either resolved path contains the other."""
    return left == right or left.is_relative_to(right) or right.is_relative_to(left)


def _validate_existing_output(output: Path, force: bool) -> None:
    """Require an unchanged export before replacing a non-empty directory."""
    if output.is_symlink():
        raise KbError(f"kb export: output directory must not be a symlink: {output}")
    if not output.exists():
        return
    if not output.is_dir():
        raise KbError(f"kb export: output path is not a directory: {output}")
    if not any(output.iterdir()):
        return
    if not force:
        raise KbError(f"kb export: output directory is not empty: {output} (use --force)")
    expected = _read_inventory(output)
    actual = _inventory(output)
    differences = []
    for path in sorted(expected.keys() | actual.keys()):
        if path not in expected:
            differences.append(f"unexpected: {path}")
        elif path not in actual:
            differences.append(f"missing: {path}")
        elif actual[path] != expected[path]:
            differences.append(f"changed: {path}")
    if differences:
        details = "\n".join(f"  {item}" for item in differences[:10])
        raise KbError(
            f"kb export: refusing --force because the export changed: {output}\n{details}"
        )


def _read_inventory(output: Path) -> dict[str, str | None]:
    marker = output / EXPORT_MARKER
    invalid = KbError(
        f"kb export: refusing --force for a non-empty directory without a valid "
        f"{EXPORT_MARKER} marker: {output}"
    )
    try:
        if marker.is_symlink() or not marker.is_file():
            raise invalid
        text = marker.read_text(encoding="utf-8")
        if text == LEGACY_EXPORT_MARKER:
            raise KbError(
                f"kb export: old export marker has no inventory. Remove {output} by hand once."
            )
        inventory = json.loads(text)
    except (OSError, ValueError) as error:
        raise invalid from error
    if (
        not isinstance(inventory, dict)
        or not inventory
        or any(
            path == EXPORT_MARKER
            or (
                digest is not None
                and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest))
            )
            for path, digest in inventory.items()
        )
    ):
        raise invalid
    return dict(inventory)


def _inventory(output: Path) -> dict[str, str | None]:
    """Hash regular files and record directories, including empty ones."""
    inventory: dict[str, str | None] = {}
    directories = [output]
    while directories:
        for path in directories.pop().iterdir():
            relative = path.relative_to(output).as_posix()
            if relative == EXPORT_MARKER:
                continue
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                inventory[relative] = None
                directories.append(path)
            elif stat.S_ISREG(mode):
                with path.open("rb") as file:
                    inventory[relative] = hashlib.file_digest(file, "sha256").hexdigest()
            else:
                # A symlink or special file can never match an exported entry.
                inventory[relative] = ""
    return inventory


def _copy_content(
    root: Path, output: Path, skipped_paths: list[tuple[str, str]] | None = None
) -> dict[str, model.Document]:
    """Copy both curated trees and render Markdown pages through the export transforms."""
    documents: dict[str, model.Document] = {}
    for area in AREAS:
        (output / area).mkdir(parents=True, exist_ok=True)
        for relative, path in _content_files(root, area, skipped_paths):
            data = _read_file(path, root, AREAS)
            destination = output / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if relative.endswith(".md"):
                text = _render_page(relative, corpus.decode_text(data))
                _write_text(destination, text)
                documents[relative] = model.parse(relative, text)
            else:
                destination.write_bytes(data)
    return documents


def _content_files(
    root: Path,
    area: str,
    skipped_paths: list[tuple[str, str]] | None = None,
    *,
    target_areas: tuple[str, ...] = AREAS,
) -> list[tuple[str, Path]]:
    """List files whose symlink targets stay within the permitted content areas."""
    start = root / area
    if not start.is_dir() or start.is_symlink():
        if start.is_symlink() and skipped_paths is not None:
            skipped_paths.append(
                (
                    start.relative_to(root).as_posix(),
                    _symlink_reason(start, root, target_areas),
                )
            )
        return []
    found: list[tuple[str, Path]] = []
    for directory, subdirectories, filenames in os.walk(start, followlinks=False):
        current = Path(directory)
        kept_directories = []
        for name in sorted(subdirectories):
            path = current / name
            if path.is_symlink():
                if skipped_paths is not None:
                    skipped_paths.append(
                        (
                            path.relative_to(root).as_posix(),
                            _symlink_reason(path, root, target_areas),
                        )
                    )
            else:
                kept_directories.append(name)
        subdirectories[:] = kept_directories
        for name in sorted(filenames):
            path = current / name
            try:
                resolved = path.resolve(strict=True)
            except (OSError, RuntimeError):
                if path.is_symlink() and skipped_paths is not None:
                    skipped_paths.append((path.relative_to(root).as_posix(), "dangling"))
                continue
            if not resolved.is_file() or not _inside_areas(resolved, root, target_areas):
                if path.is_symlink() and skipped_paths is not None:
                    skipped_paths.append(
                        (
                            path.relative_to(root).as_posix(),
                            _symlink_reason(path, root, target_areas),
                        )
                    )
                continue
            found.append((path.relative_to(root).as_posix(), resolved))
    return sorted(found)


def _inside_areas(path: Path, root: Path, areas: tuple[str, ...]) -> bool:
    """Whether a resolved file is within one of the permitted content areas."""
    return any(path.is_relative_to(root / area) for area in areas)


def _symlink_reason(path: Path, root: Path, target_areas: tuple[str, ...]) -> str:
    """Describe why a skipped symlink cannot be copied as an exported file."""
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return "dangling"
    if resolved.is_dir():
        return "a directory"
    return "outside the exported areas"


def _read_file(path: Path, root: Path, allowed_areas: tuple[str, ...] | None = None) -> bytes:
    """Read a file only after confirming that it remains inside the content root and areas."""
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise OSError(f"file target is outside the content root: {path}")
    if allowed_areas is not None and not _inside_areas(resolved, root, allowed_areas):
        raise OSError(f"file target is outside the permitted content areas: {path}")
    return resolved.read_bytes()


def _render_page(path: str, text: str) -> str:
    """Apply the Markdown transformations in parser-safe order and normalize line endings."""
    normalized = corpus.strip_bom(text).replace("\r\n", "\n").replace("\r", "\n")
    normalized = model.drop_front_matter_fields(normalized, lint.RETIRED_PAGE_FIELDS)
    normalized = sections.strip_legacy_markers(normalized)
    document = model.parse(path, normalized)
    normalized = _plain_observation_footnotes(document, normalized)
    document = model.parse(path, normalized)
    normalized = links.strip_links_outside_export(document, normalized)
    return normalized.rstrip("\n") + "\n" if normalized else ""


def _plain_observation_footnotes(document: model.Document, text: str) -> str:
    """Remove inline-code delimiters from observation locators inside footnote definitions."""
    starts = [0]
    for line in model.split_raw_lines(text):
        starts.append(starts[-1] + len(line))
    spans = [
        (
            starts[observation.line] + observation.column,
            starts[observation.end_line] + observation.end_column,
            observation.locator,
        )
        for definition in document.footnotes.definitions
        for observation in definition.observations
    ]
    for start, end, replacement in sorted(spans, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _open_conflicts(root: Path, skipped_paths: list[tuple[str, str]]) -> list[Conflict]:
    """Read open conflicts through the shared question index and front matter parser."""
    files = _content_files(
        root,
        "questions/open",
        skipped_paths,
        target_areas=("questions/open",),
    )
    paths = [path for path, _ in files]
    documents = corpus.Documents(root)
    for path, file in files:
        text = corpus.decode_text(_read_file(file, root, ("questions/open",)))
        documents.parse(path, text)

    conflicts: list[Conflict] = []
    for path in paths:
        document = documents.read(path)
        if document.front_matter_opened and not document.front_matter_closed:
            recovered = model.parse_front_matter(path, "\n".join((*document.lines, "---")))
            if question.kind(recovered) == "conflict":
                conflicts.append(
                    Conflict(
                        path,
                        locators.display_title(recovered),
                        recovered.scalar("target"),
                        (),
                        "front matter is unclosed",
                    )
                )
            continue
        if question.kind(document) != "conflict":
            continue
        target = document.scalar("target")
        title = locators.display_title(document)
        try:
            claims = question.read_claims(document)
        except question.InvalidClaims as error:
            conflicts.append(Conflict(path, title, target, (), str(error)))
            continue
        conflicts.append(Conflict(path, title, target, claims))
    return sorted(conflicts, key=lambda conflict: conflict.path)


def _write_conflict_notices(
    output: Path,
    documents: dict[str, model.Document],
    conflicts: list[Conflict],
) -> None:
    """Insert resolved conflict callouts directly after their target heading lines."""
    notices: dict[tuple[str, int], list[Conflict]] = {}
    for conflict in conflicts:
        if conflict.malformed is not None or conflict.target is None:
            continue
        locator = locators.parse_locator(conflict.target)
        document = documents.get(locator.path)
        if document is None:
            continue
        if locator.fragment in (None, "top", "title"):
            first_body_line = document.body_start
            while (
                first_body_line < len(document.lines)
                and not document.lines[first_body_line].strip()
            ):
                first_body_line += 1
            if first_body_line in document.h1_positions:
                insertion_line = first_body_line + 1
            else:
                insertion_line = document.body_start
        else:
            anchor = locators.heading_anchor(document, locator.fragment)
            if anchor is None:
                continue
            heading_line = next(
                (
                    line
                    for line, value in locators.heading_anchors(document).items()
                    if value == anchor
                ),
                None,
            )
            if heading_line is None:
                continue
            insertion_line = heading_line + 1
        notices.setdefault((locator.path, insertion_line), []).append(conflict)

    for (path, insertion_line), found in sorted(
        notices.items(), key=lambda item: (item[0][0], -item[0][1])
    ):
        page = output / path
        lines = model.split_lines(page.read_text(encoding="utf-8"))
        insertion: list[str] = []
        for conflict in found:
            if insertion:
                insertion.append("")
            insertion.extend(_callout_lines(conflict, path))
        if insertion_line < len(lines) and lines[insertion_line].strip():
            insertion.append("")
        lines[insertion_line:insertion_line] = insertion
        _write_text(page, "\n".join(lines).rstrip("\n") + "\n")
        documents[path] = model.parse(path, page.read_text(encoding="utf-8"))


def _callout_lines(conflict: Conflict, page_path: str) -> list[str]:
    """Render one warning callout with the claim sources visible."""
    lines = [f"> [!warning] Disputed: {_plain_text(conflict.title)}"]
    for claim in conflict.claims:
        text = _plain_text(" ".join(model.split_lines(claim.text)))
        source = _claim_source(claim.source, page_path)
        lines.append(f"> - {text} — {source}")
    return lines


def _claim_source(source: str, from_path: str) -> str:
    """Link source records and leave observations and personal dates as plain text."""
    if not source.startswith("sources/"):
        return _plain_text(source)
    path, separator, fragment = source.partition("#")
    href = _relative_href(from_path, path, fragment if separator else None)
    return f"[{_plain_text(source)}]({href})"


def _disputed_page(conflicts: list[Conflict], documents: dict[str, model.Document]) -> str:
    """List every open conflict, including targets that no longer resolve."""
    lines = ["# Disputed", ""]
    if not conflicts:
        lines.append("No open conflicts.")
    for index, conflict in enumerate(conflicts):
        if index:
            lines.append("")
        lines.extend((f"## {_plain_text(conflict.title)}", ""))
        if conflict.malformed is not None:
            lines.append(
                f"Malformed question: {_plain_text(conflict.path)} — "
                f"{_plain_text(conflict.malformed)}"
            )
            continue
        if conflict.target is None:
            lines.append(f"Question: {_plain_text(conflict.path)}")
            continue
        locator = locators.parse_locator(conflict.target)
        if _target_resolves(locator, documents):
            href = _relative_href(
                "disputed.md", locator.path, _resolved_fragment(locator, documents)
            )
            lines.append(f"Target: [{_plain_text(conflict.target)}]({href})")
        else:
            lines.append(f"Target: {_plain_text(conflict.target)}")
        if conflict.claims:
            lines.append("")
            lines.extend(
                f"- {_plain_text(' '.join(model.split_lines(claim.text)))} — "
                f"{_claim_source(claim.source, 'disputed.md')}"
                for claim in conflict.claims
            )
    return _generated_page("Disputed", "\n".join(lines).rstrip() + "\n")


def _target_resolves(locator: locators.Locator, documents: dict[str, model.Document]) -> bool:
    """Whether a conflict target still names an exported heading."""
    document = documents.get(locator.path)
    if document is None:
        return False
    return locator.fragment in (None, "top", "title") or (
        locators.heading_anchor(document, locator.fragment) is not None
    )


def _resolved_fragment(
    locator: locators.Locator, documents: dict[str, model.Document]
) -> str | None:
    """Return a canonical heading anchor for a resolved target, or no fragment for the page top."""
    if locator.fragment in (None, "top", "title"):
        return None
    document = documents.get(locator.path)
    if document is None:
        return None
    return locators.heading_anchor(document, locator.fragment)


def _write_indexes(output: Path, documents: dict[str, model.Document]) -> None:
    """Create a root index and one index for every directory containing Markdown pages."""
    page_paths = set(documents)
    area_directories = set(AREAS)
    for path in page_paths:
        directory = PurePosixPath(path).parent
        while directory.as_posix() not in (".", ""):
            area_directories.add(directory.as_posix())
            directory = directory.parent

    generated_paths = {
        area: _area_index_path(area, page_paths) for area in sorted(area_directories)
    }
    for area in sorted(area_directories):
        index_path = generated_paths[area]
        title = PurePosixPath(area).name.title()
        lines = [f"# {_plain_text(title)}", ""]
        pages = sorted(path for path in page_paths if PurePosixPath(path).parent.as_posix() == area)
        children = sorted(
            child
            for child in area_directories
            if PurePosixPath(child).parent.as_posix() == area and child != area
        )
        if pages:
            lines.extend(("## Pages", ""))
            lines.extend(f"- {_page_link(path, index_path, documents[path])}" for path in pages)
        if children:
            if pages:
                lines.append("")
            lines.extend(("## Areas", ""))
            lines.extend(
                f"- {_markdown_link(PurePosixPath(child).name, index_path, generated_paths[child])}"
                for child in children
            )
        _write_text(output / index_path, _generated_page(title, "\n".join(lines).rstrip() + "\n"))

    root_lines = ["# Knowledge base", "", "## Areas", ""]
    root_lines.extend(
        f"- {_markdown_link(area.title(), 'index.md', generated_paths[area])}"
        for area in AREAS
        if area in generated_paths
    )
    _write_text(
        output / "index.md",
        _generated_page("Knowledge base", "\n".join(root_lines).rstrip() + "\n"),
    )


def _area_index_path(area: str, page_paths: set[str]) -> str:
    """Choose an area index name without replacing a real page in that directory."""
    candidate = f"{area}/index.md"
    if candidate not in page_paths:
        return candidate
    candidate = f"{area}/index.generated.md"
    number = 2
    while candidate in page_paths:
        candidate = f"{area}/index.generated-{number}.md"
        number += 1
    return candidate


def _page_link(path: str, from_path: str, document: model.Document) -> str:
    """A link to one page using its current title."""
    return _markdown_link(locators.display_title(document), from_path, path)


def _markdown_link(
    label: str, from_path: str, target_path: str, fragment: str | None = None
) -> str:
    """Render a relative Markdown link with URL-escaped path and fragment text."""
    return f"[{_plain_text(label)}]({_relative_href(from_path, target_path, fragment)})"


def _relative_href(from_path: str, target_path: str, fragment: str | None = None) -> str:
    """Make a URL-safe relative link between content-relative Markdown pages."""
    relative = posixpath.relpath(target_path, posixpath.dirname(from_path) or ".")
    href = quote(relative, safe="/-._~")
    if fragment is not None:
        href += "#" + quote(fragment, safe="-._~")
    return href


def _recent_changes(
    root: Path,
    git_directory: Path,
    documents: dict[str, model.Document],
    *,
    commit_id: str | None = None,
) -> list[RecentCommit]:
    """Read the newest 100 first-parent commits that changed exported Markdown pages."""
    result = git.run(
        root,
        f"--git-dir={git_directory}",
        "log",
        "--first-parent",
        "--no-decorate",
        "--no-notes",
        "--no-show-signature",
        "--name-status",
        "-z",
        "--max-count=100",
        f"--format={_LOG_FORMAT}",
        commit_id or "HEAD",
        "--",
        ":(top,glob)knowledge/**/*.md",
        ":(top,glob)sources/**/*.md",
        optional_locks=False,
    )
    if result.returncode != 0:
        message = result.stderr.strip() or "Git command failed"
        raise KbError(f"kb export: {message}")

    commits: list[RecentCommit] = []
    for record in result.stdout.split("\x1e")[1:]:
        fields = record.split("\x00", 3)
        if len(fields) != 4:
            continue
        commit_date, subject = fields[1], fields[2]
        name_status = fields[3].removeprefix("\x00").removeprefix("\n").removesuffix("\n")
        changes = publish.parse_name_status(name_status) if name_status else []
        pages: dict[str, Change] = {}
        for change in changes:
            if not _is_page(change.path):
                continue
            pages[change.path] = Change(
                change.path,
                change.status == "D" or change.path not in documents,
            )
        if pages:
            commits.append(
                RecentCommit(commit_date, subject, tuple(pages[path] for path in sorted(pages)))
            )
        if len(commits) == RECENT_LIMIT:
            break
    return commits


def _is_page(path: str) -> bool:
    """Whether Git reports a Markdown page under an exported area."""
    return path.endswith(".md") and path.startswith(("knowledge/", "sources/"))


def _recent_page(changes: list[RecentCommit], documents: dict[str, model.Document]) -> str:
    """Render up to 100 commits with their changed pages as nested lists."""
    lines = ["# Recent changes", ""]
    if not changes:
        lines.append("No recent page changes.")
    for commit in changes:
        lines.append(f"- {commit.date} — {_plain_text(commit.subject)}")
        lines.extend(f"  - {_recent_page_title(change, documents)}" for change in commit.pages)
    return _generated_page("Recent changes", "\n".join(lines) + "\n")


def _recent_page_title(change: Change, documents: dict[str, model.Document]) -> str:
    """Render a changed page link, leaving deleted paths unlinked."""
    if change.deleted:
        return _plain_text(change.path)
    document = documents.get(change.path)
    assert document is not None
    return _markdown_link(locators.display_title(document), "recent.md", change.path)


def _plain_text(value: str) -> str:
    """Escape generated prose for Markdown and encode characters that can form HTML."""
    escaped: list[str] = []
    list_marker = re.match(r"[ \t]*(?:[-+]|[0-9]+[.)])(?=\s|$)", value)
    marker_character = -1
    if list_marker is not None:
        marker_character = list_marker.end() - 1
    for index, character in enumerate(value):
        if character == "&":
            escaped.append("&amp;")
        elif character == "<":
            escaped.append("&lt;")
        elif character == ">":
            escaped.append("&gt;")
        elif character in _MARKDOWN_SPECIAL or index == marker_character:
            escaped.append("\\" + character)
        else:
            escaped.append(character)
    return "".join(escaped)


def _generated_page(title: str, body: str) -> str:
    """Add stable title metadata to a generated Markdown page."""
    return f'---\ntitle: "{observation.escape(title)}"\n---\n\n{body}'


def _write_text(path: Path, text: str) -> None:
    """Write deterministic UTF-8 Markdown with LF line endings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8", newline="\n")


def _replace_output(staging: Path, output: Path, *, force: bool) -> None:
    """Replace the destination only after the entire export has been built."""
    _validate_existing_output(output, force)
    if not output.exists():
        staging.rename(output)
        return
    backup = Path(tempfile.mkdtemp(prefix="kb-export-previous-", dir=output.parent))
    backup.rmdir()
    try:
        output.rename(backup)
        _validate_existing_output(backup, force)
        _preserve_output_modes(staging, backup)
        staging.rename(output)
    except BaseException:
        if backup.exists():
            # Never delete what is now at DIR: it may be another process's directory.
            if output.exists() or output.is_symlink():
                sys.stderr.write(f"kb export: previous export kept at {backup}\n")
            else:
                backup.rename(output)
        raise
    try:
        shutil.rmtree(backup)
    except OSError as error:
        sys.stderr.write(f"kb export: cannot remove previous export at {backup}: {error}\n")


def _preserve_output_modes(staging: Path, backup: Path) -> None:
    """Carry over permissions on the output root and regular files being replaced."""
    for path in staging.rglob("*"):
        if not path.is_file():
            continue
        previous = backup / path.relative_to(staging)
        try:
            mode = previous.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        if stat.S_ISREG(mode):
            path.chmod(stat.S_IMODE(mode))
    staging.chmod(stat.S_IMODE(backup.stat().st_mode))
