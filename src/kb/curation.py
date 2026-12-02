"""Pure batch state, selection, validation, and transitions for guided curation."""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from typing import Literal, cast

from kb import articles, dates
from kb.locators import parse_locator

SCHEMA_VERSION = 5
PAGE_SCHEMA_VERSION = 6
# Version 2 members have no shown_bytes; their budget counted original bytes. They stay readable.
SUPPORTED_VERSIONS = frozenset({2, 3, 4, SCHEMA_VERSION, PAGE_SCHEMA_VERSION})
_PAGE_VERSIONS = frozenset({4, PAGE_SCHEMA_VERSION})
_UPSTREAM_VERSIONS = frozenset({SCHEMA_VERSION, PAGE_SCHEMA_VERSION})
MAX_REPORT_ITEMS = 8
Disposition = Literal["incorporated", "duplicate", "ephemeral"]
Status = Literal["pending", "archiving", "complete", "deferred", "dropped"]
_RUN = re.compile(r"[0-9]{8}T[0-9]{6}-[0-9a-f]{8}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SECTION = re.compile(r"[1-9][0-9]*(?:\.[1-9][0-9]*)?")
_DESTINATION_FRAGMENTS = frozenset({"title", "top"})
_WINDOWS_FORBIDDEN = frozenset('<>:"/\\|?*')
_TOP_FIELDS = (
    "schema_version",
    "id",
    "created",
    "max_bytes",
    "selected_bytes",
    "synchronized",
    "base_commit",
    "members",
)
_PAGE_FIELDS = (*_TOP_FIELDS, "kind", "pages", "title")
_UPSTREAM_FIELDS = (*_TOP_FIELDS, "last_upstream")
_PAGE_UPSTREAM_FIELDS = (*_PAGE_FIELDS, "last_upstream")
_MEMBER_FIELDS_V2 = (
    "filename",
    "original_sha256",
    "original_bytes",
    "status",
    "disposition",
    "destinations",
    "reason",
    "archive_sha256",
)
_MEMBER_FIELDS = (*_MEMBER_FIELDS_V2[:3], "shown_bytes", *_MEMBER_FIELDS_V2[3:])
_DISPOSITIONS = frozenset({"incorporated", "duplicate", "ephemeral"})
_STATUSES = frozenset({"pending", "archiving", "complete", "deferred", "dropped"})


class StateError(ValueError):
    """A batch state value violates the persisted schema or its invariants."""


class SelectionError(ValueError):
    """An explicit selection cannot be formed within the supplied byte budget."""


@dataclass(frozen=True)
class Destination:
    """A canonical knowledge locator and its heading at the time of completion."""

    locator: str
    heading: str | None

    def __post_init__(self) -> None:
        validate_destination(self)


@dataclass(frozen=True)
class Member:
    """One selected observation and its persisted outcome or recovery intent."""

    filename: str
    original_sha256: str
    original_bytes: int
    status: Status = "pending"
    disposition: Disposition | None = None
    destinations: tuple[Destination, ...] = ()
    reason: str | None = None
    archive_sha256: str | None = None
    # The bytes that curate next shows. None in a version 2 manifest.
    shown_bytes: int | None = None

    def __post_init__(self) -> None:
        validate_member(self)

    @property
    def budget_bytes(self) -> int:
        """The bytes that count against the batch budget."""
        return self.original_bytes if self.shown_bytes is None else self.shown_bytes


@dataclass(frozen=True)
class Batch:
    """The versioned, local state for an observation or page batch."""

    schema_version: int
    id: str
    created: str
    max_bytes: int
    selected_bytes: int
    members: tuple[Member, ...]
    synchronized: bool = False
    base_commit: str | None = None
    pages: tuple[str, ...] = ()
    title: str | None = None
    questions: tuple[str, ...] = ()
    last_upstream: str | None = None

    def __post_init__(self) -> None:
        validate_batch(self)


@dataclass(frozen=True)
class PendingInput:
    """An observation snapshot supplied to the pure selector."""

    filename: str
    content: bytes
    created_date: date | None
    shown_bytes: int | None = None

    @property
    def size(self) -> int:
        """The byte count used by the selection budget: what curate next shows."""
        return len(self.content) if self.shown_bytes is None else self.shown_bytes


@dataclass(frozen=True)
class Selection:
    """The chosen inputs and the reports for inputs that did not fit."""

    selected: tuple[PendingInput, ...]
    skipped: tuple[PendingInput, ...]
    larger_than_budget: tuple[PendingInput, ...]
    selected_bytes: int


def make_run_id(when: datetime, suffix: str) -> str:
    """Build a portable batch identifier from UTC time and an injected random suffix."""
    if when.tzinfo is None or when.utcoffset() is None:
        raise StateError("batch timestamp must be timezone-aware")
    if not re.fullmatch(r"[0-9a-f]{8}", suffix):
        raise StateError("batch suffix must be eight lowercase hexadecimal digits")
    try:
        normalized = when.astimezone(UTC)
    except OverflowError as error:
        raise StateError(
            "batch timestamp must normalize to a representable UTC timestamp"
        ) from error
    return f"{normalized:%Y%m%dT%H%M%S}-{suffix}"


def make_member(filename: str, content: bytes, shown_bytes: int | None = None) -> Member:
    """Snapshot one input's name, exact byte length, SHA-256, and shown byte length.

    shown_bytes defaults to the original length.
    """
    return Member(
        filename=filename,
        original_sha256=hashlib.sha256(content).hexdigest(),
        original_bytes=len(content),
        shown_bytes=len(content) if shown_bytes is None else shown_bytes,
    )


def select(
    inputs: Iterable[PendingInput],
    max_bytes: int,
    explicit_names: Iterable[str] | None = None,
) -> Selection:
    """Select inputs in date/name order, or preserve an explicit caller order."""
    _nonnegative_int(max_bytes, "max_bytes")
    candidates = tuple(inputs)
    names = [item.filename for item in candidates]
    for name in names:
        validate_filename(name)
    if len(names) != len(set(names)):
        raise SelectionError("duplicate pending filename")

    by_name = {item.filename: item for item in candidates}
    if explicit_names is not None:
        requested = tuple(explicit_names)
        for name in requested:
            validate_filename(name)
        if len(requested) != len(set(requested)):
            raise SelectionError("duplicate filename in explicit selection")
        missing = [name for name in requested if name not in by_name]
        if missing:
            raise SelectionError("pending observation not found: " + ", ".join(missing))
        selected = tuple(by_name[name] for name in requested)
        total = sum(item.size for item in selected)
        if total > max_bytes:
            raise SelectionError(
                f"explicit selection is {total} bytes, over --max-bytes {max_bytes}"
            )
        if max_bytes == 0:
            return Selection((), selected, (), 0)
        return Selection(selected, (), (), total)

    ordered = sorted(
        candidates,
        key=lambda item: (
            item.created_date is None,
            item.created_date or date.max,
            item.filename,
        ),
    )
    if max_bytes == 0:
        zero_budget_skipped = tuple(ordered)
        zero_budget_larger = tuple(item for item in ordered if item.size > 0)
        return Selection((), zero_budget_skipped, zero_budget_larger, 0)

    chosen: list[PendingInput] = []
    skipped: list[PendingInput] = []
    larger: list[PendingInput] = []
    total = 0
    for item in ordered:
        if item.size > max_bytes:
            larger.append(item)
            skipped.append(item)
        elif item.size <= max_bytes - total:
            chosen.append(item)
            total += item.size
        else:
            skipped.append(item)
    return Selection(tuple(chosen), tuple(skipped), tuple(larger), total)


def make_batch(
    run_id: str,
    created: datetime,
    max_bytes: int,
    members: Iterable[Member],
    *,
    synchronized: bool = False,
    base_commit: str | None = None,
    pages: tuple[str, ...] = (),
    title: str | None = None,
) -> Batch:
    """Create a validated batch with byte totals derived from its members."""
    if created.tzinfo is None or created.utcoffset() is None:
        raise StateError("batch created timestamp must be timezone-aware")
    try:
        normalized = created.astimezone(UTC)
    except OverflowError as error:
        raise StateError(
            "batch created timestamp must normalize to a representable UTC timestamp"
        ) from error
    timestamp = normalized.isoformat(timespec="seconds").replace("+00:00", "Z")
    # A member without a shown size counts its original bytes.
    ordered_members = tuple(
        member
        if member.shown_bytes is not None
        else replace(member, shown_bytes=member.original_bytes)
        for member in members
    )
    total = sum(member.budget_bytes for member in ordered_members)
    return Batch(
        PAGE_SCHEMA_VERSION if pages else SCHEMA_VERSION,
        run_id,
        timestamp,
        max_bytes,
        total,
        ordered_members,
        synchronized,
        base_commit,
        pages,
        title,
    )


def with_last_upstream(batch: Batch, commit: str | None) -> Batch:
    """Upgrade a batch manifest and record the last upstream commit it checked."""
    schema_version = PAGE_SCHEMA_VERSION if batch.pages else SCHEMA_VERSION
    members = tuple(
        member
        if member.shown_bytes is not None
        else replace(member, shown_bytes=member.original_bytes)
        for member in batch.members
    )
    return replace(
        batch,
        schema_version=schema_version,
        members=members,
        last_upstream=commit,
    )


def render_batch(batch: Batch) -> str:
    """Serialize validated state as stable UTF-8 JSON with a final newline."""
    validate_batch(batch)
    return json.dumps(_batch_object(batch), ensure_ascii=False, indent=2) + "\n"


def load_batch(text: str) -> Batch:
    """Parse strict JSON state, rejecting duplicate keys and malformed combinations."""
    try:
        value = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (json.JSONDecodeError, StateError) as error:
        raise StateError(f"invalid batch JSON: {error}") from error
    if not isinstance(value, dict):
        raise StateError("batch must be a JSON object")
    version = value.get("schema_version")
    if type(version) is not int or version not in SUPPORTED_VERSIONS:
        raise StateError(f"unsupported batch schema version: {version!r}")
    fields: tuple[str, ...] = _TOP_FIELDS
    if version in _PAGE_VERSIONS:
        fields = _PAGE_FIELDS
        if version in _UPSTREAM_VERSIONS:
            fields = _PAGE_UPSTREAM_FIELDS
        if "questions" in value:
            fields = (*fields, "questions")
    elif version in _UPSTREAM_VERSIONS:
        fields = _UPSTREAM_FIELDS
    _exact_fields(value, fields, "batch")
    members_value = value["members"]
    if not isinstance(members_value, list):
        raise StateError("batch members must be an array")
    members = tuple(_member_from_object(item, version) for item in members_value)
    synchronized = _boolean(value["synchronized"], "batch synchronized")
    base_commit = _nullable_string(value["base_commit"], "batch base_commit")
    pages: tuple[str, ...] = ()
    title = None
    if version in _PAGE_VERSIONS:
        if value["kind"] != "pages" or not isinstance(value["pages"], list):
            raise StateError("page batch must have kind 'pages' and a pages array")
        pages = tuple(_string(path, "batch page") for path in value["pages"])
        title = _nullable_string(value["title"], "batch title")
    questions = value.get("questions", [])
    if not isinstance(questions, list):
        raise StateError("batch questions must be an array")
    return Batch(
        schema_version=version,
        id=_string(value["id"], "batch id"),
        created=_string(value["created"], "batch created"),
        max_bytes=_integer(value["max_bytes"], "batch max_bytes"),
        selected_bytes=_integer(value["selected_bytes"], "batch selected_bytes"),
        members=members,
        synchronized=synchronized,
        base_commit=base_commit,
        pages=pages,
        title=title,
        questions=tuple(_string(path, "batch question") for path in questions),
        last_upstream=(
            _nullable_string(value["last_upstream"], "batch last_upstream")
            if version in _UPSTREAM_VERSIONS
            else None
        ),
    )


def is_commit_id(value: str) -> bool:
    """Whether value is a full lowercase hexadecimal Git object identifier."""
    return _COMMIT.fullmatch(value) is not None


def validate_batch(batch: Batch) -> None:
    """Raise StateError unless the batch and every member satisfy the schema."""
    if type(batch.schema_version) is not int or batch.schema_version not in SUPPORTED_VERSIONS:
        raise StateError(f"unsupported batch schema version: {batch.schema_version!r}")
    validate_run_id(batch.id)
    _validate_timestamp(batch.created)
    _nonnegative_int(batch.max_bytes, "max_bytes")
    _nonnegative_int(batch.selected_bytes, "selected_bytes")
    if type(batch.synchronized) is not bool:
        raise StateError("synchronized must be a boolean")
    if batch.base_commit is not None and not (
        type(batch.base_commit) is str and is_commit_id(batch.base_commit)
    ):
        raise StateError("base_commit must be a full lowercase hexadecimal commit identifier")
    if batch.last_upstream is not None and not (
        type(batch.last_upstream) is str and is_commit_id(batch.last_upstream)
    ):
        raise StateError("last_upstream must be a full lowercase hexadecimal commit identifier")
    if batch.schema_version in _PAGE_VERSIONS:
        _validate_page_batch(batch)
        return
    if batch.pages or batch.title is not None or batch.questions:
        raise StateError("only page batches can have pages or a title")
    if not batch.members:
        raise StateError("batch must contain at least one member")
    filenames = [member.filename for member in batch.members]
    if len(filenames) != len(set(filenames)):
        raise StateError("batch contains duplicate filenames")
    for member in batch.members:
        validate_member(member)
        if (member.shown_bytes is None) != (batch.schema_version == 2):
            raise StateError(
                f"schema version {batch.schema_version} members "
                + ("have no shown_bytes" if batch.schema_version == 2 else "need shown_bytes")
            )
    total = sum(member.budget_bytes for member in batch.members)
    if batch.selected_bytes != total:
        raise StateError(f"selected_bytes is {batch.selected_bytes}, expected {total}")
    if total > batch.max_bytes:
        raise StateError("selected bytes exceed max_bytes")


def _validate_page_batch(batch: Batch) -> None:
    if batch.members or batch.max_bytes or batch.selected_bytes:
        raise StateError("page batches cannot have observations or a byte budget")
    if not batch.pages or any(not articles.is_page_path(path) for path in batch.pages):
        raise StateError("page batches need Markdown paths under knowledge/")
    if len(batch.pages) != len(set(batch.pages)):
        raise StateError("page batch contains duplicate paths")
    if any(
        not path.startswith("questions/open/")
        or not articles.is_page_path("knowledge/" + path.removeprefix("questions/open/"))
        for path in batch.questions
    ):
        raise StateError("page batch questions must be Markdown paths under questions/open/")
    if len(batch.questions) != len(set(batch.questions)):
        raise StateError("page batch contains duplicate question paths")
    if batch.title is not None and (
        not _valid_reason(batch.title)
        or "\0" in batch.title
        or batch.title.splitlines() != [batch.title]
    ):
        raise StateError("page batch title must be a nonempty single line")


def validate_member(member: Member) -> None:
    """Raise StateError unless a member's path, hashes, and outcome agree."""
    validate_filename(member.filename)
    _validate_hash(member.original_sha256, "original_sha256")
    _nonnegative_int(member.original_bytes, "original_bytes")
    if member.shown_bytes is not None:
        _nonnegative_int(member.shown_bytes, "shown_bytes")
    if member.status not in _STATUSES:
        raise StateError(f"invalid member status: {member.status!r}")
    for destination in member.destinations:
        validate_destination(destination)
    locators = [destination.locator for destination in member.destinations]
    if len(locators) != len(set(locators)):
        raise StateError("member contains duplicate destinations")

    if member.status == "pending":
        if _has_outcome(member):
            raise StateError("pending member cannot contain an outcome")
        return
    if member.status in ("archiving", "complete"):
        if member.disposition not in _DISPOSITIONS:
            raise StateError(f"{member.status} member needs a valid disposition")
        _validate_outcome_fields(member)
        _validate_hash(member.archive_sha256, "archive_sha256")
        return
    if member.status in ("deferred", "dropped") and (
        member.disposition is not None
        or member.destinations
        or member.archive_sha256 is not None
        or not _valid_reason(member.reason)
    ):
        raise StateError(f"{member.status} member needs only a nonempty single-line reason")


def validate_destination(destination: Destination) -> None:
    """Validate a canonical knowledge locator and its paired heading snapshot."""
    if not isinstance(destination.locator, str) or not destination.locator:
        raise StateError("destination locator must be a nonempty string")
    locator = parse_locator(destination.locator)
    path = locator.path
    path_object = PurePosixPath(path)
    if (
        not path.startswith("knowledge/")
        or not path.endswith(".md")
        or "\\" in path
        or path_object.is_absolute()
        or path_object.as_posix() != path
        or any(part in ("", ".", "..") for part in path.split("/"))
    ):
        raise StateError(f"unsafe destination path: {path!r}")
    if (
        locator.fragment is not None
        and locator.fragment not in _DESTINATION_FRAGMENTS
        and not _SECTION.fullmatch(locator.fragment)
    ):
        raise StateError(f"invalid destination fragment: {locator.fragment!r}")
    canonical = path if locator.fragment is None else f"{path}#{locator.fragment}"
    if destination.locator != canonical:
        raise StateError(f"destination locator is not canonical: {destination.locator!r}")
    if locator.fragment is None:
        if destination.heading is not None:
            raise StateError("whole-article destination must not have a heading")
    elif not _valid_reason(destination.heading):
        raise StateError("fragment destination needs a nonempty single-line heading")


def begin_archive(
    member: Member,
    disposition: Disposition,
    destinations: Iterable[Destination],
    reason: str | None,
    archive_sha256: str,
) -> Member:
    """Record a recoverable archive intent for a pending member."""
    if member.status != "pending":
        raise StateError(f"cannot archive member in {member.status} state")
    return replace(
        member,
        status="archiving",
        disposition=disposition,
        destinations=tuple(destinations),
        reason=reason,
        archive_sha256=archive_sha256,
    )


def finish_archive(member: Member) -> Member:
    """Mark a persisted archive intent complete without changing its outcome."""
    if member.status != "archiving":
        raise StateError(f"cannot finish member in {member.status} state")
    return replace(member, status="complete")


def defer_member(member: Member, reason: str) -> Member:
    """Defer an unchanged pending member with a single-line reason."""
    if member.status != "pending":
        raise StateError(f"cannot defer member in {member.status} state")
    return replace(member, status="deferred", reason=reason)


def drop_member(member: Member, reason: str) -> Member:
    """Drop a changed or missing pending member without describing file operations."""
    if member.status != "pending":
        raise StateError(f"cannot drop member in {member.status} state")
    return replace(member, status="dropped", reason=reason)


def replace_member(batch: Batch, updated: Member) -> Batch:
    """Return a validated batch with one existing member replaced by filename."""
    members = tuple(
        updated if member.filename == updated.filename else member for member in batch.members
    )
    if all(member.filename != updated.filename for member in batch.members):
        raise StateError(f"not a batch member: {updated.filename}")
    return replace(batch, members=members)


def is_settled(batch: Batch) -> bool:
    """Whether every member has a final local outcome, ready for publication."""
    return all(member.status in {"complete", "deferred", "dropped"} for member in batch.members)


def validate_filename(filename: str) -> None:
    """Refuse paths and names that can escape the direct pending directory."""
    if (
        not isinstance(filename, str)
        or not filename
        or filename.startswith(".")
        or not filename.endswith(".md")
        or filename in {".", ".."}
        or any(character in _WINDOWS_FORBIDDEN or ord(character) < 32 for character in filename)
        or filename.endswith((".", " "))
        or PurePosixPath(filename).name != filename
    ):
        raise StateError(f"unsafe pending filename: {filename!r}")


def validate_run_id(run_id: str) -> None:
    """Refuse nonportable batch identifiers and invalid timestamp portions."""
    if not isinstance(run_id, str) or _RUN.fullmatch(run_id) is None:
        raise StateError(f"unsafe batch id: {run_id!r}")
    try:
        datetime.strptime(run_id[:15], "%Y%m%dT%H%M%S")
    except ValueError as error:
        raise StateError(f"unsafe batch id: {run_id!r}") from error


def _member_from_object(value: object, version: int) -> Member:
    if not isinstance(value, dict):
        raise StateError("batch member must be a JSON object")
    _exact_fields(value, _MEMBER_FIELDS_V2 if version == 2 else _MEMBER_FIELDS, "batch member")
    destinations_value = value["destinations"]
    if not isinstance(destinations_value, list):
        raise StateError("member destinations must be an array")
    destinations = tuple(_destination_from_object(item) for item in destinations_value)
    disposition_value = value["disposition"]
    if disposition_value is not None and (
        not isinstance(disposition_value, str) or disposition_value not in _DISPOSITIONS
    ):
        raise StateError(f"invalid member disposition: {disposition_value!r}")
    status_value = value["status"]
    if not isinstance(status_value, str) or status_value not in _STATUSES:
        raise StateError(f"invalid member status: {status_value!r}")
    return Member(
        filename=_string(value["filename"], "member filename"),
        original_sha256=_string(value["original_sha256"], "member original_sha256"),
        original_bytes=_integer(value["original_bytes"], "member original_bytes"),
        status=cast(Status, status_value),
        disposition=cast(Disposition | None, disposition_value),
        destinations=destinations,
        reason=_nullable_string(value["reason"], "member reason"),
        archive_sha256=_nullable_string(value["archive_sha256"], "member archive_sha256"),
        shown_bytes=None if version == 2 else _integer(value["shown_bytes"], "member shown_bytes"),
    )


def _destination_from_object(value: object) -> Destination:
    if not isinstance(value, dict):
        raise StateError("member destination must be a JSON object")
    _exact_fields(value, ("locator", "heading"), "member destination")
    return Destination(
        locator=_string(value["locator"], "destination locator"),
        heading=_nullable_string(value["heading"], "destination heading"),
    )


def _batch_object(batch: Batch) -> dict[str, object]:
    value: dict[str, object] = {
        "schema_version": batch.schema_version,
        "id": batch.id,
        "created": batch.created,
        "max_bytes": batch.max_bytes,
        "selected_bytes": batch.selected_bytes,
        "synchronized": batch.synchronized,
        "base_commit": batch.base_commit,
        "members": [_member_object(member) for member in batch.members],
    }
    if batch.schema_version in _UPSTREAM_VERSIONS:
        value["last_upstream"] = batch.last_upstream
    if batch.pages:
        value.update(kind="pages", pages=list(batch.pages), title=batch.title)
    if batch.questions:
        value["questions"] = list(batch.questions)
    return value


def _member_object(member: Member) -> dict[str, object]:
    shown = {} if member.shown_bytes is None else {"shown_bytes": member.shown_bytes}
    return {
        "filename": member.filename,
        "original_sha256": member.original_sha256,
        "original_bytes": member.original_bytes,
        **shown,
        "status": member.status,
        "disposition": member.disposition,
        "destinations": [
            {"locator": destination.locator, "heading": destination.heading}
            for destination in member.destinations
        ],
        "reason": member.reason,
        "archive_sha256": member.archive_sha256,
    }


def _validate_outcome_fields(member: Member) -> None:
    if member.disposition in {"incorporated", "duplicate"}:
        if not member.destinations or member.reason is not None:
            raise StateError(f"{member.disposition} member needs destinations and no reason")
    elif member.disposition == "ephemeral" and (
        member.destinations or not _valid_reason(member.reason)
    ):
        raise StateError("ephemeral member needs a reason and no destinations")


def _has_outcome(member: Member) -> bool:
    return any(
        (
            member.disposition is not None,
            bool(member.destinations),
            member.reason is not None,
            member.archive_sha256 is not None,
        )
    )


def _validate_timestamp(value: str) -> None:
    if not isinstance(value, str):
        raise StateError("batch created timestamp must be a string")
    parsed = dates.parse_aware(value)
    if parsed is None or parsed.utcoffset() != UTC.utcoffset(parsed):
        raise StateError("batch created timestamp must be an ISO UTC timestamp")


def _validate_hash(value: str | None, name: str) -> None:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise StateError(f"{name} must be a lowercase SHA-256 hash")


def _valid_reason(value: str | None) -> bool:
    return (
        isinstance(value, str) and bool(value.strip()) and "\n" not in value and "\r" not in value
    )


def _nonnegative_int(value: object, name: str) -> None:
    if type(value) is not int or value < 0:
        raise StateError(f"{name} must be a nonnegative integer")


def _string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise StateError(f"{name} must be a string")
    return value


def _nullable_string(value: object, name: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise StateError(f"{name} must be a string or null")
    return value


def _boolean(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise StateError(f"{name} must be a boolean")
    return value


def _integer(value: object, name: str) -> int:
    if type(value) is not int:
        raise StateError(f"{name} must be an integer")
    return value


def _exact_fields(value: Mapping[str, object], fields: tuple[str, ...], name: str) -> None:
    if tuple(value) != fields:
        missing = [field for field in fields if field not in value]
        extra = [field for field in value if field not in fields]
        if missing or extra:
            details = []
            if missing:
                details.append("missing " + ", ".join(missing))
            if extra:
                details.append("unknown " + ", ".join(extra))
            raise StateError(f"{name} has " + " and ".join(details))


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise StateError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise StateError(f"invalid JSON constant: {value}")
