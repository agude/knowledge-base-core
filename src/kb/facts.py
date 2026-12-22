"""Private claim records. The original fields are immutable across settlement."""

import hashlib
import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from kb import curation, git, locators, model, scratch, snapshot
from kb.content_paths import fixed_directory
from kb.errors import KbError

ID = re.compile(r"[0-9]{8}-[a-f0-9]{16}")
TARGET = re.compile(
    r"(?:repo:[\w.-]+(?::[0-9]+)?(?:/[\w.-]+)+|(?:local|skill):[\w.-]+|wiki|documents)"
)
OPEN = "facts/open"
ARCHIVED = "facts/archived"


def identifier(word: str) -> str:
    value = word.removeprefix("fact:")
    if not ID.fullmatch(value):
        raise KbError("facts: invalid fact ID")
    return value


def origin(directory: Path) -> str | None:
    """Match only a remote host and full path. Never persist URL credentials."""
    result = git.run(directory, "remote", "get-url", "origin")
    if result.returncode:
        return None
    return normalize_origin(result.stdout.strip())


def normalize_origin(url: str) -> str | None:
    if "://" not in url:
        match = re.fullmatch(r"(?:[^/@]+@)?([\w.-]+):(.+)", url)
        if not match or len(match[1]) == 1:
            return None
        url = f"ssh://{match[1]}/{match[2]}"
    parsed = urlsplit(url)
    if parsed.scheme not in ("https", "ssh", "git") or not parsed.hostname:
        return None
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path.strip("/").removesuffix(".git")
    if not path:
        return None
    return normalize_target(f"repo:{parsed.hostname}{port}/{path}")


def normalize_target(target: str) -> str:
    if not target.startswith("repo:") or not TARGET.fullmatch(target):
        return target
    host, path = target[5:].split("/", 1)
    host = host.lower()
    path = path.removesuffix(".git")
    if host.split(":")[0] == "github.com":
        path = path.lower()
    return f"repo:{host}/{path}"


@dataclass(frozen=True)
class Fact:
    id: str
    created: str
    batch: str
    sources: tuple[str, ...]
    basis: str
    target: str
    claim: str
    supersedes: str = ""
    outcome: str = ""
    settled: str = ""
    destination: str = ""
    commit: str = ""
    reason: str = ""
    heading: str = ""

    @property
    def path(self) -> str:
        return f"{ARCHIVED if self.outcome else OPEN}/{self.id}.md"

    def validate(self) -> None:
        if not ID.fullmatch(self.id):
            raise KbError("facts: invalid record ID")
        curation.validate_run_id(self.batch)
        date.fromisoformat(self.created)
        if not self.sources or not self.claim.strip() or not self.basis.strip():
            raise KbError("facts: sources, basis and claim are required")
        if self.basis not in {
            "observed",
            "decision",
            "user-decision",
            "user-report",
            "inference",
            "requirement",
        }:
            raise KbError(f"facts: invalid basis {self.basis!r}")
        if not TARGET.fullmatch(self.target) or ".." in self.target:
            raise KbError(f"facts: invalid owner {self.target!r}")
        for source in self.sources:
            path = locators.parse_locator(source).path
            if not path.startswith("observations/archived/"):
                raise KbError("facts: expected an archived source")
            curation.validate_filename(path.removeprefix("observations/archived/"))
        if self.supersedes and identifier(self.supersedes) != self.supersedes:
            raise KbError("facts: supersedes requires a bare ID")
        if not self.outcome:
            if any((self.destination, self.settled, self.commit, self.reason, self.heading)):
                raise KbError("facts: open claim has settlement fields")
            return
        date.fromisoformat(self.settled)
        if self.destination.startswith("fact:") and self.outcome not in {"duplicate", "superseded"}:
            raise KbError("facts: direct references require duplicate or superseded")
        if self.outcome == "dismissed":
            if not self.reason.strip():
                raise KbError("facts: dismissal needs a reason")
        elif (
            self.outcome not in {"incorporated", "duplicate", "filed", "superseded"}
            or not self.destination.strip()
        ):
            raise KbError("facts: invalid outcome or missing destination")
        if self.commit and not curation.is_commit_id(self.commit):
            raise KbError("facts: invalid commit")
        if self.outcome == "superseded":
            identifier(self.destination)
        if self.outcome == "filed" and not re.fullmatch(
            r"https://[^\s@]+|local:[\w.-]+", self.destination
        ):
            raise KbError("facts: supply a confirmed issue URL or local:ID")
        if (
            self.outcome == "incorporated"
            and self.target.startswith(("local:", "repo:"))
            and not self.commit
        ):
            raise KbError("facts: repository incorporation needs a commit")

    def render(self) -> str:
        self.validate()
        fields = []
        for key, value in vars(self).items():
            if key != "claim" and value:
                fields.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
        return "\n".join(["---", *fields, "---", "", self.claim.strip(), ""])

    def original(self) -> "Fact":
        return replace(
            self, outcome="", settled="", destination="", commit="", reason="", heading=""
        )


def parse(text: str) -> Fact:
    """The writer emits a restricted YAML subset with JSON values."""
    try:
        front, body = text.removeprefix("---\n").split("\n---\n", 1)
        fields = {}
        for line in front.splitlines():
            key, raw = line.split(": ", 1)
            if key in fields:
                raise ValueError
            fields[key] = json.loads(raw)
        sources = fields.pop("sources")
        if not isinstance(sources, list) or not all(
            isinstance(v, str) for v in [*sources, *fields.values()]
        ):
            raise ValueError
        fact = Fact(sources=tuple(sources), claim=body.strip(), **fields)
        if fact.render() != text:
            raise ValueError
        return fact
    except (ValueError, KeyError, TypeError) as error:
        raise KbError("facts: invalid fact record") from error


def read_path(root: Path, path: str) -> Fact:
    folder, _, name = path.rpartition("/")
    identifier(name.removesuffix(".md"))
    if folder not in (OPEN, ARCHIVED):
        raise KbError("facts: invalid directory")
    fixed_directory(root, folder, command="facts", create=False)
    return _read_record(root, path)


def _read_record(root: Path, path: str) -> Fact:
    file = root / path
    if file.is_symlink() or not file.is_file():
        raise KbError(f"facts: missing or unsafe record {path}")
    try:
        fact = parse(file.read_text(encoding="utf-8"))
    except KbError as error:
        raise KbError(f"{path}: {error}") from error
    except (UnicodeError, OSError) as error:
        raise KbError(f"facts: cannot read record {path}") from error
    if fact.path != path:
        raise KbError(f"facts: path disagrees with record {path}")
    return fact


def read(root: Path, word: str) -> Fact:
    name = identifier(word)
    matches = [
        f"{folder}/{name}.md"
        for folder in (OPEN, ARCHIVED)
        if (root / folder / f"{name}.md").exists()
    ]
    if len(matches) != 1:
        raise KbError(f"facts: missing or ambiguous fact {name}")
    return read_path(root, matches[0])


def records(root: Path, folder: str) -> Iterable[Fact]:
    if folder not in (OPEN, ARCHIVED):
        raise KbError("facts: invalid directory")
    directory = fixed_directory(root, folder, command="facts", create=False, optional=True)
    if directory:
        for path in sorted(directory.glob("*.md")):
            yield _read_record(root, f"{folder}/{path.name}")


def snapshot_records(content: snapshot.GitFiles) -> Iterable[Fact]:
    for path, (mode, data) in content.files.items():
        if path.startswith("facts/") and path.endswith(".md"):
            try:
                fact = parse(data.decode().replace("\r\n", "\n"))
            except (ValueError, KbError) as error:
                raise KbError(f"facts: invalid record {path}") from error
            if fact.path != path or mode == "120000":
                raise KbError(f"facts: unexpected record {path}")
            yield fact


def validate_graph(items: Iterable[Fact]) -> None:
    by_id: dict[str, Fact] = {}
    successors: dict[str, str] = {}
    for fact in items:
        if fact.id in by_id:
            raise KbError(f"facts: conflicting records for {fact.id}")
        by_id[fact.id] = fact
    for fact in by_id.values():
        if fact.supersedes:
            if fact.supersedes not in by_id or fact.supersedes in successors:
                raise KbError(
                    f"facts: missing predecessor or competing successors for {fact.supersedes}"
                )
            successors[fact.supersedes] = fact.id
        if fact.destination.startswith("fact:") or fact.outcome == "superseded":
            other = by_id.get(identifier(fact.destination))
            if not other:
                raise KbError("facts: missing reference")
            if fact.outcome == "duplicate":
                if other.outcome not in {"incorporated", "filed"}:
                    raise KbError("facts: duplicate needs an archived canonical fact")
            elif fact.outcome != "superseded" or other.supersedes != fact.id:
                raise KbError("facts: invalid successor")
    seen: set[str] = set()
    for start in successors:
        chain: set[str] = set()
        while start in successors and start not in seen:
            if start in chain:
                raise KbError("facts: successor cycle")
            chain.add(start)
            start = successors[start]
        seen.update(chain)


def validate_sources(root: Path, fact: Fact, pending: str = "") -> None:
    for source in fact.sources:
        locator = locators.parse_locator(source)
        path = locator.path
        if pending and path == f"observations/archived/{pending}":
            path = f"observations/pending/{pending}"
        source_path = root / path
        if (
            source_path.is_symlink()
            or not source_path.is_file()
            or not source_path.resolve().is_relative_to(root.resolve())
        ):
            raise KbError(f"facts: missing or unsafe source {source}")
        if locator.fragment:
            document = model.parse(locator.path, source_path.read_text(encoding="utf-8-sig"))
            if locators.select(document, locator.fragment) is None:
                raise KbError(f"facts: missing source section {source}")


def publish(
    root: Path, git_directory: Path, fact: Fact, previous_digest: str | None = None
) -> None:
    """Link a complete file into place. An exact replay after interruption is safe."""
    directory = fact.path.rsplit("/", 1)[0]
    fixed_directory(root, directory, command="facts", create=True)
    file = root / fact.path
    temporary = scratch.create_file(
        scratch.shared_directory(git_directory, "facts"),
        "fact-",
        ".tmp",
        fact.render().encode(),
        flush=True,
    )
    try:
        try:
            os.link(temporary, file)
        except FileExistsError:
            existing = read_path(root, fact.path)
            if existing == fact:
                return
            # A completed, unpublished extraction may refresh derived fields.
            if (
                existing.batch != fact.batch
                or previous_digest is None
                or hashlib.sha256(existing.render().encode()).hexdigest() != previous_digest
            ):
                raise KbError(
                    f"facts: existing record differs from intent at {fact.path}"
                ) from None
            temporary.replace(file)
    finally:
        temporary.unlink(missing_ok=True)


def validate_incoming(root: Path, target: str) -> None:
    """Refuse invalid upstream changes before advancing the local branch."""
    base = git.run(root, "merge-base", "HEAD", target)
    if base.returncode:
        raise KbError("facts: cannot determine common ancestor")
    validate_integration(root, base.stdout.strip(), target)


def validate_integration(root: Path, upstream: str, revision: str = "HEAD") -> None:
    """Detect clean text merges that contradict either side's published claims."""
    if revision == "HEAD" and not (root / "facts").exists() and not (root / "facts").is_symlink():
        listing = git.run(root, "ls-tree", upstream, "--", "facts")
        if listing.returncode or listing.stdout:
            raise KbError("facts: cannot verify upstream records or facts directory removed")
        return
    # A normal observation-only push should not need a scan of the entire archive.
    delta = git.run(root, "diff", "--quiet", upstream, revision, "--", "facts")
    if delta.returncode == 0:
        return
    if delta.returncode != 1:
        raise KbError("facts: cannot compare integrated records")
    current = list(snapshot_records(snapshot.read_revision(root, "facts", revision, "facts")))
    validate_graph(current)
    by_id = {item.id: item for item in current}
    # Validate any previous record changed or removed by the merge. New evidence
    # belongs in a manifest, never in an already published claim.
    changed = git.run(
        root,
        "diff",
        "--relative",
        "--no-renames",
        "--name-only",
        "-z",
        "--diff-filter=MDT",
        upstream,
        revision,
        "--",
        "facts",
    )
    if changed.returncode:
        raise KbError("facts: cannot compare upstream records")
    for path in changed.stdout.split("\0"):
        if not path:
            continue
        if not path.startswith(OPEN + "/"):
            raise KbError(f"facts: published archive changed at {path}")
        previous = git.run(root, "show", f"{upstream}:./{path}")
        if previous.returncode:
            raise KbError("facts: cannot read prior claim")
        before = parse(previous.stdout)
        after = by_id.get(before.id)
        if after is None or not after.outcome or before != after.original():
            raise KbError("facts: settlement altered the published claim")
