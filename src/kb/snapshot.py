"""Read publication files from the worktree or the effective Git index."""

import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

from kb import commit, corpus, git, git_paths
from kb.content_paths import fixed_directory
from kb.errors import KbError

REGULAR_MODES = frozenset({"100644", "100755"})


class Content(Protocol):
    """The file operations needed by publication validation."""

    def markdown_files(self, under: str = "knowledge") -> list[str]: ...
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

    def markdown_files(self, under: str = "knowledge") -> list[str]:
        prefix = "" if under in {"", "."} else under.rstrip("/") + "/"
        return sorted(
            path
            for path in self.files
            if (not prefix or path.startswith(prefix))
            and path.endswith(".md")
            and not any(part.startswith(".") for part in PurePosixPath(path).parts)
        )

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
            target = Path(entry[1].decode("utf-8")).as_posix()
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
        return self.files.get(path)

    def is_file(self, path: str) -> bool:
        entry = self.entry(self.resolve(path))
        return entry is not None and entry[0] in REGULAR_MODES

    def read_bytes(self, path: str) -> bytes:
        resolved = self.resolve(path)
        if resolved not in self.files:
            raise FileNotFoundError(path)
        return self.files[resolved][1]


def read_index(root: Path) -> GitFiles:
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
    return _read_blobs(root, entries, "hook")


def read_head(root: Path, command: str) -> GitFiles:
    """Read the committed baseline; an unborn branch has an empty snapshot."""
    head, error = commit.read_head(root, allow_unborn=True)
    if error is not None:
        raise KbError(f"{command}: cannot read publication baseline HEAD")
    if head is None:
        return GitFiles(root, {})
    prefix = git_paths.repository_prefix(root, command)
    listing = git.run_bytes(
        root,
        "ls-tree",
        "-r",
        "-z",
        "--full-tree",
        head,
        "--",
        prefix or ".",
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
    return _read_blobs(root, entries, command)


def _read_blobs(root: Path, entries: list[tuple[str, str, bytes]], command: str) -> GitFiles:
    """Read exact blob bytes shared by index and committed-tree snapshots."""
    result = git.run_bytes(
        root,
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
    return GitFiles(root, files)
