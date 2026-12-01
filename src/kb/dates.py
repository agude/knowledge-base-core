"""Today's date. KB_TODAY fixes it, so tests and reproducible runs get the same answers."""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import groupby

from kb.errors import KbError

ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_LEADING_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?![\w-])")
_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_DATE_LIKE = (
    r"(?:[0-9]{4}(?:[-/.][0-9]+){1,2}(?:T[0-9][0-9:.+-]*Z?)?|"
    r"[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-9]{2,4}|"
    rf"[0-9]{{8}}|{_MONTH}\.?\s+(?:[0-9]{{1,2}},?\s+)?[0-9]{{4}}|"
    rf"[0-9]{{1,2}}\s+{_MONTH}\.?\s+[0-9]{{4}})"
)
_HEADING_DATE = re.compile(rf"(?<![\w/]){_DATE_LIKE}(?![\w/])", re.IGNORECASE)
_AS_OF = re.compile(
    rf"\bas\s+of\s+(?P<date>{_DATE_LIKE}|[0-9]{{4}})(?![\w/-])",
    re.IGNORECASE,
)
_BACKTICKS = re.compile(
    r"\\[\\`] | (?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`) | `+",
    re.DOTALL | re.VERBOSE,
)


@dataclass(frozen=True)
class AsOfMention:
    """One date-like expression after 'as of', with its zero-based source line."""

    line: int
    column: int
    text: str
    date: date | None


def heading_has_date(heading: str) -> bool:
    """Whether a heading contains a date-like expression."""
    return _HEADING_DATE.search(heading) is not None


def as_of_mentions(lines: Sequence[str]) -> Iterator[AsOfMention]:
    """Find dates and malformed date-like expressions in prose, skipping inline code."""
    for has_text, block in groupby(enumerate(lines), key=lambda item: bool(item[1].strip())):
        if not has_text:
            continue
        prose = list(block)
        text = "\n".join(line for _, line in prose)
        text = _BACKTICKS.sub(_mask_code, text)
        line = prose[0][0]
        offset = 0
        for match in _AS_OF.finditer(text):
            line_offset = text.count("\n", offset, match.start())
            line += line_offset
            previous_newline = text.rfind("\n", 0, match.start())
            column = match.start() if previous_newline < 0 else match.start() - previous_newline - 1
            offset = match.start()
            written = match["date"]
            yield AsOfMention(line, column, " ".join(written.split()), parse_date(written))


def _mask_code(match: re.Match[str]) -> str:
    """Preserve escapes, unmatched backticks, and the line numbers around code spans."""
    if match["ticks"] is None:
        return match[0]
    # A marker keeps the date phrase from spanning an inline code span.
    return "\0" + "\n" * match[0].count("\n")


def parse_date(text: str) -> date | None:
    """The date written as YYYY-MM-DD, or None for any other text."""
    if not ISO_DATE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def leading_date(text: str) -> date | None:
    """Parse a leading YYYY-MM-DD date followed by a nonword, nonhyphen, or end."""
    match = _LEADING_DATE.match(text)
    return None if match is None else parse_date(match[0])


def parse_aware(text: str) -> datetime | None:
    """An ISO timestamp with a time zone, as written; None for any other text."""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def to_utc(value: datetime) -> datetime | None:
    """The same instant in UTC, or None when it falls outside years 1 to 9999."""
    try:
        return value.astimezone(UTC)
    except OverflowError:
        return None


def parse_utc(text: str) -> datetime | None:
    """An ISO timestamp with a time zone, normalized to UTC; None otherwise."""
    parsed = parse_aware(text)
    return None if parsed is None else to_utc(parsed)


def today(environ: Mapping[str, str]) -> date:
    """KB_TODAY when it is set, else the local date.

    Raises KbError when KB_TODAY is set but is not a YYYY-MM-DD date.
    """
    fixed = environ.get("KB_TODAY", "")
    if not fixed:
        return date.today()
    parsed = parse_date(fixed)
    if parsed is None:
        raise KbError(f"knowledge base: KB_TODAY must be YYYY-MM-DD, not {fixed}")
    return parsed


def now(environ: Mapping[str, str]) -> datetime:
    """KB_NOW as a timezone-aware ISO timestamp, else the current UTC time."""
    fixed = environ.get("KB_NOW", "")
    if not fixed:
        return datetime.now(UTC)
    parsed = parse_aware(fixed)
    if parsed is None:
        raise KbError(
            f"knowledge base: KB_NOW must be a time-zone-aware ISO timestamp, not {fixed}"
        )
    utc = to_utc(parsed)
    if utc is None:
        raise KbError(
            f"knowledge base: KB_NOW must normalize to a representable UTC timestamp, not {fixed}"
        )
    return utc
