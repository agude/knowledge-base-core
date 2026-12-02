"""Build a deterministic, publishable Markdown tree from the curated content areas."""

import os
import posixpath
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from kb import corpus, links, locators, model, question, sections
from kb.errors import KbError

AREAS = ("knowledge", "sources")
DEPRECATED_FIELDS = frozenset({"ttl", "verified", "sources", "conflict"})
RECENT_LIMIT = 100
_LOG_FORMAT = "%x1e%H%x00%cs%x00%s%x00"


@dataclass(frozen=True)
class Change:
    """One changed Markdown page and the commit that changed it."""

    path: str
    date: str
    subject: str
    deleted: bool


@dataclass(frozen=True)
class Conflict:
    """One open conflict question and its claims."""

    path: str
    title: str
    target: str
    claims: tuple[question.Claim, ...]


def build(destination: Path, root: Path, git_directory: Path | None, *, force: bool) -> None:
    """Export curated pages and generated indexes, conflict notices, and recent changes."""
    destination = destination.expanduser()
    content_root = root.resolve()
    if not content_root.is_dir():
        raise KbError(f"kb export: content root is not a directory: {root}")

    resolved_git_directory = _git_directory(content_root, git_directory)
    if destination.is_symlink():
        raise KbError(f"kb export: output directory must not be a symlink: {destination}")
    output = destination.resolve()
    _validate_destination(output, content_root, resolved_git_directory)
    if output.exists():
        if not output.is_dir():
            raise KbError(f"kb export: output path is not a directory: {destination}")
        if any(output.iterdir()) and not force:
            raise KbError(f"kb export: output directory is not empty: {destination} (use --force)")

    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="kb-export-", dir=output.parent) as temporary:
            staging = Path(temporary) / "tree"
            staging.mkdir()
            documents = _copy_content(content_root, staging)
            conflicts = _read_conflicts(content_root)
            _write_conflict_notices(staging, documents, conflicts)
            _write_indexes(staging, documents)
            changes = _recent_changes(content_root, resolved_git_directory, documents)
            _write_text(staging / "recent.md", _recent_page(changes, documents))
            _write_text(staging / "disputed.md", _disputed_page(conflicts, documents))
            _replace_output(staging, output, Path(temporary))
    except KbError:
        raise
    except (OSError, RuntimeError, UnicodeError, ValueError, subprocess.SubprocessError) as error:
        raise KbError(f"kb export: {error}") from error


def _git_directory(root: Path, supplied: Path | None) -> Path:
    """Resolve the Git directory without inspecting root when the caller supplied one."""
    if supplied is not None:
        result = supplied.expanduser().resolve()
        if not result.is_dir():
            raise KbError(f"kb export: Git directory is not a directory: {supplied}")
        return result
    git_directory = _run_git(root, None, ("rev-parse", "--absolute-git-dir")).strip()
    if not git_directory:
        raise KbError(f"kb export: cannot find the Git directory for {root}")
    return Path(git_directory).resolve()


def _validate_destination(output: Path, root: Path, git_directory: Path) -> None:
    """Refuse output paths that can replace or overlap protected directories."""
    home = Path.home().resolve()
    if output == Path("/") or output == home:
        raise KbError(f"kb export: refusing unsafe output directory: {output}")
    if _overlaps(output, root):
        raise KbError(f"kb export: output directory must be outside the content root: {root}")
    if _overlaps(output, git_directory):
        raise KbError(
            f"kb export: output directory must be outside the Git directory: {git_directory}"
        )


def _overlaps(left: Path, right: Path) -> bool:
    """Whether either resolved path contains the other."""
    return left == right or left.is_relative_to(right) or right.is_relative_to(left)


def _run_git(root: Path, git_directory: Path | None, arguments: tuple[str, ...]) -> str:
    """Run Git against its explicit directory, or against the content worktree."""
    command = ["git"]
    if git_directory is None:
        command.extend(("-C", str(root)))
    else:
        command.append(f"--git-dir={git_directory}")
    command.extend(arguments)
    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0"},
        )
    except subprocess.CalledProcessError as error:
        message = error.stderr.strip() or "Git command failed"
        raise KbError(f"kb export: {message}") from error
    return result.stdout


def _copy_content(root: Path, output: Path) -> dict[str, model.Document]:
    """Copy both curated trees and render Markdown pages through the export transforms."""
    documents: dict[str, model.Document] = {}
    for area in AREAS:
        (output / area).mkdir(parents=True, exist_ok=True)
        for relative, path in _content_files(root, area):
            data = _read_file(path, root)
            destination = output / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if relative.endswith(".md"):
                text = _render_page(relative, corpus.decode_text(data))
                _write_text(destination, text)
                documents[relative] = model.parse(relative, text)
            else:
                destination.write_bytes(data)
    return documents


def _content_files(root: Path, area: str) -> list[tuple[str, Path]]:
    """List regular files in an exported area, retaining safe file-symlink names."""
    start = root / area
    if not start.is_dir() or start.is_symlink():
        return []
    found: list[tuple[str, Path]] = []
    for directory, subdirectories, filenames in os.walk(start, followlinks=False):
        current = Path(directory)
        subdirectories[:] = sorted(
            name for name in subdirectories if not (current / name).is_symlink()
        )
        for name in sorted(filenames):
            path = current / name
            try:
                resolved = path.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if not resolved.is_relative_to(root) or not resolved.is_file():
                continue
            found.append((path.relative_to(root).as_posix(), resolved))
    return sorted(found)


def _read_file(path: Path, root: Path) -> bytes:
    """Read a file target after confirming that it remains inside the content root."""
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise OSError(f"file target is outside the content root: {path}")
    return resolved.read_bytes()


def _render_page(path: str, text: str) -> str:
    """Apply the Markdown transformations in parser-safe order and normalize line endings."""
    normalized = corpus.strip_bom(text).replace("\r\n", "\n").replace("\r", "\n")
    normalized = model.drop_front_matter_fields(normalized, DEPRECATED_FIELDS)
    normalized = sections.strip_legacy_markers(normalized)
    document = model.parse(path, normalized)
    normalized = _plain_observation_footnotes(document, normalized)
    document = model.parse(path, normalized)
    normalized = links.strip_links_outside_export(document, normalized)
    return normalized.rstrip("\n") + "\n" if normalized else ""


def _plain_observation_footnotes(document: model.Document, text: str) -> str:
    """Remove inline-code delimiters from observation locators inside footnote definitions."""
    starts = [0]
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    spans = [
        (
            starts[observation.line] + observation.column,
            starts[observation.line] + observation.end_column,
            observation.text,
        )
        for definition in document.footnotes.definitions
        for observation in definition.observations
    ]
    for start, end, replacement in sorted(spans, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _read_conflicts(root: Path) -> list[Conflict]:
    """Read open conflict questions in content-path order."""
    conflicts = []
    for path, file in _content_files(root, "questions/open"):
        document = model.parse_front_matter(path, corpus.decode_text(_read_file(file, root)))
        if question.kind(document) != "conflict":
            continue
        target = document.scalar("target")
        if target is None:
            continue
        try:
            claims = question.read_claims(document)
        except question.InvalidClaims as error:
            raise KbError(f"kb export: {path}: {error}") from error
        conflicts.append(Conflict(path, locators.display_title(document), target, claims))
    return sorted(conflicts, key=lambda conflict: conflict.path)


def _write_conflict_notices(
    output: Path,
    documents: dict[str, model.Document],
    conflicts: list[Conflict],
) -> None:
    """Insert resolved conflict callouts directly after their target heading lines."""
    notices: dict[tuple[str, int], list[Conflict]] = {}
    for conflict in conflicts:
        locator = locators.parse_locator(conflict.target)
        document = documents.get(locator.path)
        if document is None or locator.fragment is None:
            continue
        anchor = locators.heading_anchor(document, locator.fragment)
        if anchor is None:
            continue
        line = next(
            (line for line, value in locators.heading_anchors(document).items() if value == anchor),
            None,
        )
        if line is not None:
            notices.setdefault((locator.path, line), []).append(conflict)

    for (path, heading_line), found in sorted(
        notices.items(), key=lambda item: (item[0][0], -item[0][1])
    ):
        page = output / path
        lines = page.read_text(encoding="utf-8").splitlines()
        insertion: list[str] = []
        for conflict in found:
            if insertion:
                insertion.append("")
            insertion.extend(_callout_lines(conflict, path))
        if heading_line + 1 < len(lines) and lines[heading_line + 1].strip():
            insertion.append("")
        lines[heading_line + 1 : heading_line + 1] = insertion
        _write_text(page, "\n".join(lines).rstrip("\n") + "\n")
        documents[path] = model.parse(path, page.read_text(encoding="utf-8"))


def _callout_lines(conflict: Conflict, page_path: str) -> list[str]:
    """Render one warning callout with the claim sources visible."""
    lines = [f"> [!warning] Disputed: {_plain_text(conflict.title)}"]
    for claim in conflict.claims:
        text = " ".join(claim.text.splitlines())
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
        locator = locators.parse_locator(conflict.target)
        if _target_resolves(locator, documents):
            href = _relative_href("disputed.md", locator.path, locator.fragment)
            lines.append(f"Target: [{_plain_text(conflict.target)}]({href})")
        else:
            lines.append(f"Target: {_plain_text(conflict.target)}")
        if conflict.claims:
            lines.append("")
            lines.extend(
                f"- {' '.join(claim.text.splitlines())} — "
                f"{_claim_source(claim.source, 'disputed.md')}"
                for claim in conflict.claims
            )
    return "\n".join(lines).rstrip() + "\n"


def _target_resolves(locator: locators.Locator, documents: dict[str, model.Document]) -> bool:
    """Whether a conflict target still names an exported heading."""
    document = documents.get(locator.path)
    if document is None:
        return False
    return (
        locator.fragment is None or locators.heading_anchor(document, locator.fragment) is not None
    )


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
        lines = [f"# {_plain_text(PurePosixPath(area).name.title())}", ""]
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
        _write_text(output / index_path, "\n".join(lines).rstrip() + "\n")

    root_lines = ["# Knowledge base", "", "## Areas", ""]
    root_lines.extend(
        f"- {_markdown_link(area.title(), 'index.md', generated_paths[area])}"
        for area in AREAS
        if area in generated_paths
    )
    _write_text(output / "index.md", "\n".join(root_lines).rstrip() + "\n")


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
) -> list[Change]:
    """Read first-parent page changes newest-first from Git's name-status log."""
    output = _run_git(
        root,
        git_directory,
        (
            "log",
            "--first-parent",
            "--diff-merges=first-parent",
            "--no-decorate",
            "--no-notes",
            "--no-show-signature",
            "--name-status",
            "-z",
            f"--format={_LOG_FORMAT}",
        ),
    )
    changes: list[Change] = []
    for commit in _parse_log(output):
        pages = sorted({path for _, path in commit.paths if _is_page(path)})
        for path in pages:
            deleted = path not in documents
            changes.append(Change(path, commit.date, commit.subject, deleted))
    return changes[:RECENT_LIMIT]


@dataclass(frozen=True)
class _Commit:
    date: str
    subject: str
    paths: tuple[tuple[str, str], ...]


def _parse_log(output: str) -> list[_Commit]:
    """Parse Git's NUL-separated name-status records and rename pairs."""
    commits = []
    for record in output.split("\x1e")[1:]:
        fields = record.split("\x00")
        if len(fields) < 3:
            continue
        commit_date, subject = fields[1], fields[2]
        status_fields = fields[3:]
        if status_fields:
            if status_fields[0] == "":
                status_fields.pop(0)
            if status_fields:
                status_fields[0] = status_fields[0].removeprefix("\n")
            if status_fields and status_fields[-1].endswith("\n"):
                status_fields[-1] = status_fields[-1][:-1]
        changes: list[tuple[str, str]] = []
        index = 0
        while index < len(status_fields):
            status = status_fields[index]
            index += 1
            if not status:
                continue
            if status[0] in {"R", "C"}:
                if index + 1 >= len(status_fields):
                    break
                index += 1
                path = status_fields[index]
                index += 1
            else:
                if index >= len(status_fields):
                    break
                path = status_fields[index]
                index += 1
            changes.append((status, path))
        commits.append(_Commit(commit_date, subject, tuple(changes)))
    return commits


def _is_page(path: str) -> bool:
    """Whether Git reports a Markdown page under an exported area."""
    return path.endswith(".md") and path.startswith(("knowledge/", "sources/"))


def _recent_page(changes: list[Change], documents: dict[str, model.Document]) -> str:
    """Render up to 100 per-page changes with the commit's date and subject."""
    lines = ["# Recent changes", ""]
    if not changes:
        lines.append("No recent page changes.")
    for change in changes:
        if change.deleted:
            title = _plain_text(change.path)
        else:
            document = documents.get(change.path)
            title = (
                _markdown_link(locators.display_title(document), "recent.md", change.path)
                if document is not None
                else _markdown_link(PurePosixPath(change.path).stem, "recent.md", change.path)
            )
        lines.append(f"- {change.date} — {title} — {_plain_text(change.subject)}")
    return "\n".join(lines) + "\n"


def _plain_text(value: str) -> str:
    """Escape Markdown label and prose punctuation without changing its visible text."""
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]").replace("|", "\\|")


def _write_text(path: Path, text: str) -> None:
    """Write deterministic UTF-8 Markdown with LF line endings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8", newline="\n")


def _replace_output(staging: Path, output: Path, temporary: Path) -> None:
    """Replace the destination only after the entire export has been built."""
    if not output.exists():
        staging.rename(output)
        return
    backup = temporary / "previous"
    output.rename(backup)
    try:
        staging.rename(output)
    except OSError:
        backup.rename(output)
        raise
