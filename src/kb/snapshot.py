"""Read publication files from the worktree or the effective Git index."""

import stat
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Protocol
from urllib.parse import quote

from kb import commit, corpus, git, git_paths
from kb.content_paths import fixed_directory
from kb.errors import KbError

REGULAR_MODES = frozenset({"100644", "100755"})


class Content(Protocol):
    """The file operations needed by publication validation."""

    @property
    def root(self) -> Path: ...

    def markdown_files(self, under: str = "knowledge") -> list[str]: ...
    def matching_markdown(self, targets: Collection[str]) -> list[str]: ...
    def resolve(self, path: str) -> str: ...
    def is_file(self, path: str) -> bool: ...
    def read_bytes(self, path: str) -> bytes: ...
    def entry(self, path: str) -> tuple[str, bytes] | None: ...


@dataclass(frozen=True)
class Worktree:
    """A live worktree view used when no Git snapshot is supplied."""

    root: Path

    def markdown_files(self, under: str = "knowledge") -> list[str]:
        return corpus.markdown_files(self.root, under)

    def matching_markdown(self, targets: Collection[str]) -> list[str]:
        needles = _search_needles(targets)
        aliases = _symlink_aliases(self.root, targets)
        needles = tuple(sorted(set(needles) | set(_search_needles(aliases))))
        return [
            path
            for path in self.markdown_files(".")
            if any(needle in self.read_bytes(path) for needle in needles)
        ]

    def resolve(self, path: str) -> str:
        return (self.root / path).resolve().relative_to(self.root).as_posix()

    def is_file(self, path: str) -> bool:
        return (self.root / self.resolve(path)).is_file()

    def read_bytes(self, path: str) -> bytes:
        return (self.root / self.resolve(path)).read_bytes()

    def entry(self, path: str) -> tuple[str, bytes] | None:
        """Read the mode and bytes without following links."""
        try:
            fixed_directory(self.root, path.rsplit("/", 1)[0], command="snapshot", create=False)
        except KbError:
            return None
        target = self.root / path
        try:
            mode = target.lstat().st_mode
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(mode):
            return ("120000" if stat.S_ISLNK(mode) else "nonregular"), b""
        return ("100755" if mode & stat.S_IXUSR else "100644"), target.read_bytes()


@dataclass(frozen=True)
class GitFiles:
    """Blob bytes and link modes from one Git snapshot, independent of the worktree."""

    root: Path
    files: Mapping[str, tuple[str, bytes]]
    object_ids: Mapping[str, bytes] = field(default_factory=dict)
    indexed: bool = False
    treeish: str | None = None
    command: str = "hook"
    path_prefix: str = ""
    git_directory: Path | None = None
    _object_cache: dict[bytes, bytes] = field(default_factory=dict, compare=False)

    def markdown_files(self, under: str = "knowledge") -> list[str]:
        prefix = "" if under in {"", "."} else under.rstrip("/") + "/"
        return sorted(
            path
            for path in self.files
            if (not prefix or path.startswith(prefix))
            and path.endswith(".md")
            and self.files[path][0] != "160000"
            and not any(part.startswith(".") for part in PurePosixPath(path).parts)
        )

    def matching_markdown(self, targets: Collection[str]) -> list[str]:
        """Find Markdown files that may refer to one of the target basenames."""
        aliases = {
            path
            for path, (mode, _) in self.files.items()
            if mode == "120000" and _resolves_to(self, path, targets)
        }
        search_targets = set(targets) | aliases
        if not self.indexed and self.treeish is None:
            return [
                path
                for path in self.markdown_files(".")
                if any(
                    needle in self.read_bytes(path) for needle in _search_needles(search_targets)
                )
            ]

        matches: set[str] = set()
        for needle in _search_needles(search_targets):
            command = [
                "grep",
                "--text",
                "--full-name",
                "-l",
                "-z",
                "-F",
                "-e",
                needle.decode("utf-8"),
            ]
            if self.indexed:
                command.append("--cached")
            else:
                command.append(self.treeish or "")
            result = git.run_bytes(
                self.root,
                *self._git_arguments(),
                *command,
                "--",
                ".",
            )
            if result.returncode not in {0, 1}:
                detail = result.stderr.decode("utf-8", errors="replace").rstrip("\n")
                raise KbError(f"{self.command}: cannot search publication snapshot: {detail}")
            matches.update(
                git_paths.to_content_path(self._grep_path(path), self.path_prefix)
                for path in result.stdout.split(b"\0")
                if path
            )

        markdown = set(self.markdown_files("."))
        return sorted(matches & markdown)

    def resolve(self, path: str) -> str:
        pending = list(PurePosixPath(path).parts)
        resolved: list[str] = []
        followed = 0
        while pending:
            part = pending.pop(0)
            if part == "..":
                if not resolved:
                    raise ValueError("path resolves outside the content repository")
                resolved.pop()
                continue
            if part in ("", "."):
                continue
            if part == "/":
                raise ValueError("path resolves outside the content repository")
            resolved.append(part)
            entry = self.files.get("/".join(resolved))
            if entry is None or entry[0] != "120000":
                continue
            followed += 1
            if followed > 40:
                raise ValueError("article symlink cycle")
            target = Path(self._blob("/".join(resolved), entry[1]).decode("utf-8")).as_posix()
            resolved.pop()
            if Path(target).is_absolute():
                try:
                    target = Path(target).relative_to(self.root).as_posix()
                except ValueError:
                    raise ValueError("path resolves outside the content repository") from None
                resolved = []
            pending = list(PurePosixPath(target).parts) + pending
        return "/".join(resolved)

    def entry(self, path: str) -> tuple[str, bytes] | None:
        entry = self.files.get(path)
        if entry is None:
            return None
        return entry[0], self._blob(path, entry[1])

    def is_file(self, path: str) -> bool:
        entry = self.files.get(self.resolve(path))
        return entry is not None and entry[0] in REGULAR_MODES

    def read_bytes(self, path: str) -> bytes:
        resolved = self.resolve(path)
        entry = self.entry(resolved)
        if entry is None:
            raise FileNotFoundError(path)
        return entry[1]

    def _blob(self, path: str, contents: bytes) -> bytes:
        object_id = self.object_ids.get(path)
        if object_id is None:
            return contents
        if object_id not in self._object_cache:
            result = git.run_bytes(
                self.root,
                *self._git_arguments(),
                "cat-file",
                "blob",
                object_id.decode("ascii"),
            )
            if result.returncode:
                raise KbError(f"{self.command}: cannot read snapshot blob for {path}")
            self._object_cache[object_id] = result.stdout
        return self._object_cache[object_id]

    def _grep_path(self, path: bytes) -> str:
        """Remove Git grep's treeish prefix from a full repository-relative path."""
        decoded = path.decode("utf-8")
        prefix = f"{self.treeish}:" if self.treeish is not None else None
        return decoded.removeprefix(prefix) if prefix is not None else decoded

    def _git_arguments(self) -> tuple[str, ...]:
        if self.git_directory is None:
            return ()
        return ("--git-dir", str(self.git_directory))


def read_index(root: Path, *, lazy: bool = False) -> GitFiles:
    """Read indexed blobs without checkout filters, honoring Git's GIT_INDEX_FILE."""
    prefix = git_paths.repository_prefix(root, "hook")
    listing = git.run_bytes(root, "ls-files", "--stage", "--full-name", "-z", "--", ".")
    if listing.returncode:
        raise KbError("hook: cannot read the effective index")
    entries: list[tuple[str, str, bytes]] = []
    for record in listing.stdout.split(b"\0"):
        if not record:
            continue
        metadata, name = record.split(b"\t", 1)
        raw_mode, object_id, stage = metadata.split()
        if stage != b"0":
            raise KbError("hook: cannot validate an unmerged index")
        path = git_paths.to_content_path(name.decode("utf-8"), prefix)
        entries.append((path, raw_mode.decode("ascii"), object_id))
    if lazy:
        return _lazy_files(root, entries, "hook", indexed=True, path_prefix=prefix)
    return _read_blobs(root, entries, "hook", indexed=True, path_prefix=prefix)


def index_paths(root: Path, command: str = "hook") -> frozenset[str]:
    """List indexed content paths without reading any blob data."""
    prefix = git_paths.repository_prefix(root, command)
    listing = git.run_bytes(root, "ls-files", "--cached", "--full-name", "-z", "--", ".")
    if listing.returncode:
        raise KbError(f"{command}: cannot read the effective index")
    return frozenset(
        git_paths.to_content_path(name.decode("utf-8"), prefix)
        for name in listing.stdout.split(b"\0")
        if name
    )


def read_head(
    root: Path,
    command: str,
    *,
    lazy: bool = False,
    commit_id: str | None = None,
    git_directory: Path | None = None,
    paths: tuple[str, ...] | None = None,
) -> GitFiles:
    """Read HEAD or a selected commit; an unborn branch has an empty snapshot."""
    if commit_id is None and git_directory is None:
        head, error = commit.read_head(root, allow_unborn=True)
        if error is not None:
            raise KbError(f"{command}: cannot read publication baseline HEAD")
    elif commit_id is not None:
        head = commit_id
    else:
        assert git_directory is not None
        result = git.run(
            root,
            "--git-dir",
            str(git_directory),
            "rev-parse",
            "--verify",
            "HEAD",
        )
        if result.returncode != 0 or not result.stdout.strip():
            raise KbError(f"{command}: cannot read publication baseline HEAD")
        head = result.stdout.strip()
    if head is None:
        return GitFiles(root, {}, command=command, git_directory=git_directory)
    prefix = git_paths.repository_prefix(root, command)
    tree_paths = (
        tuple(git_paths.to_repository_path(path, prefix) for path in paths)
        if paths is not None
        else (prefix or ".",)
    )
    listing = git.run_bytes(
        root,
        *(("--git-dir", str(git_directory)) if git_directory is not None else ()),
        "ls-tree",
        "-r",
        "-z",
        "--full-tree",
        head,
        "--",
        *tree_paths,
    )
    if listing.returncode:
        detail = listing.stderr.decode("utf-8", errors="replace").rstrip("\n")
        raise KbError(f"{command}: cannot read publication baseline: {detail}")
    entries: list[tuple[str, str, bytes]] = []
    for record in listing.stdout.split(b"\0"):
        if not record:
            continue
        metadata, name = record.split(b"\t", 1)
        mode, kind, object_id = metadata.split()
        if kind in {b"blob", b"commit"}:
            path = git_paths.to_content_path(name.decode("utf-8"), prefix)
            entries.append((path, mode.decode("ascii"), object_id))
    if lazy:
        return _lazy_files(
            root,
            entries,
            command,
            treeish=head,
            path_prefix=prefix,
            git_directory=git_directory,
        )
    return _read_blobs(
        root,
        entries,
        command,
        treeish=head,
        path_prefix=prefix,
        git_directory=git_directory,
    )


def _read_blobs(
    root: Path,
    entries: list[tuple[str, str, bytes]],
    command: str,
    *,
    indexed: bool = False,
    treeish: str | None = None,
    path_prefix: str = "",
    git_directory: Path | None = None,
) -> GitFiles:
    """Read exact blob bytes shared by index and committed-tree snapshots."""
    result = git.run_bytes(
        root,
        *(("--git-dir", str(git_directory)) if git_directory is not None else ()),
        "cat-file",
        "--batch",
        input_bytes=b"".join(
            object_id + b"\n" for _, mode, object_id in entries if mode != "160000"
        ),
    )
    if result.returncode:
        raise KbError(f"{command}: cannot read snapshot blobs")
    files: dict[str, tuple[str, bytes]] = {}
    offset = 0
    for path, mode, object_id in entries:
        if mode == "160000":
            files[path] = mode, b""
            continue
        end = result.stdout.find(b"\n", offset)
        fields = result.stdout[offset:end].split()
        if len(fields) != 3 or fields[0] != object_id or fields[1] != b"blob":
            raise KbError(f"{command}: cannot read snapshot blob for {path}")
        size = int(fields[2])
        offset = end + 1
        files[path] = mode, result.stdout[offset : offset + size]
        offset += size + 1
    return GitFiles(
        root,
        files,
        indexed=indexed,
        treeish=treeish,
        command=command,
        path_prefix=path_prefix,
        git_directory=git_directory,
    )


def _lazy_files(
    root: Path,
    entries: list[tuple[str, str, bytes]],
    command: str,
    *,
    indexed: bool = False,
    treeish: str | None = None,
    path_prefix: str = "",
    git_directory: Path | None = None,
) -> GitFiles:
    """Keep snapshot paths and modes, fetching blob bytes only when a caller reads them."""
    files = {path: (mode, b"") for path, mode, _ in entries}
    object_ids = {path: object_id for path, mode, object_id in entries if mode != "160000"}
    return GitFiles(
        root,
        files,
        object_ids,
        indexed=indexed,
        treeish=treeish,
        command=command,
        path_prefix=path_prefix,
        git_directory=git_directory,
    )


def _search_needles(targets: Collection[str]) -> tuple[bytes, ...]:
    """Return literal and URL-encoded basenames that Markdown links may contain."""
    needles: set[bytes] = set()
    for target in targets:
        basename = PurePosixPath(target).name
        if not basename:
            continue
        needles.add(basename.encode("utf-8"))
        needles.add(quote(basename, safe="").encode("ascii"))
    return tuple(sorted(needles))


def _resolves_to(content: GitFiles, path: str, targets: Collection[str]) -> bool:
    try:
        return content.resolve(path) in targets
    except ValueError:
        return False


def _symlink_aliases(root: Path, targets: Collection[str]) -> set[str]:
    aliases: set[str] = set()
    for path in root.rglob("*"):
        if not path.is_symlink():
            continue
        try:
            resolved = path.resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
        if resolved in targets:
            aliases.add(path.relative_to(root).as_posix())
    return aliases
