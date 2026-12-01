"""Create source records and enforce their publication immutability rule."""

import unicodedata

from kb import articles, corpus, dates, locators, model, snapshot

SLUG_BYTES = 100


def render(title: str, record_date: str, origin: str, synced: str, body: str) -> str:
    """Render a record with stable front matter and its supplied body."""
    text = "---\n---\n\n" + body
    for name, value, after in (
        ("title", title, None),
        ("date", record_date, "title"),
        ("origin", origin, "date"),
        ("synced", synced, "origin"),
    ):
        text = model.edit_front_matter(text, name, value, after, quoted=name in {"title", "origin"})
    if not text.endswith("\n"):
        text += "\n"
    return text


def is_record(path: str) -> bool:
    """Select Markdown entries under sources/ for V5."""
    return path.startswith("sources/") and path.endswith(".md")


def slug(text: str) -> str:
    """Build an NFC filename slug with room for the date and a collision suffix."""
    heading = unicodedata.normalize(
        "NFC", locators.heading_slug(unicodedata.normalize("NFC", text))
    )
    slug = "-".join(part for part in heading.split("-") if part) or "record"
    encoded = slug.encode()
    if len(encoded) <= SLUG_BYTES:
        return slug
    prefix = encoded[:SLUG_BYTES].decode(errors="ignore")
    if encoded[SLUG_BYTES : SLUG_BYTES + 1] == b"-":
        return prefix
    return prefix.rpartition("-")[0] or prefix.rstrip("-")


def only_adds_superseded_by(previous: bytes, current: bytes) -> bool:
    """Whether current differs only by one literal superseded_by front matter scalar."""
    try:
        previous_bom, previous_text = corpus.split_bom(previous.decode("utf-8"))
        current_bom, current_text = corpus.split_bom(current.decode("utf-8"))
    except UnicodeDecodeError:
        return False
    if previous_bom != current_bom:
        return False
    original = model.parse_front_matter("", previous_text)
    if not original.front_matter_closed or "superseded_by" in original.front:
        return False
    updated = model.parse_front_matter("", current_text)
    if not updated.front_matter_closed or record_link(updated, "superseded_by") is None:
        return False
    return model.edit_front_matter_list(current_text, "superseded_by", ()) == previous_text


def is_link_path(path: str) -> bool:
    """Whether a path can be written literally as a record link."""
    return articles.is_page_path(path, "sources") and not any(char in path for char in "'\"")


def record_link(document: model.Document, name: str) -> str | None:
    """Read a single literal record path without scalar unquoting or escapes."""
    fields = [field for field in document.front_fields if field.name == name]
    if len(fields) != 1 or fields[0].block:
        return None
    literal = document.lines[fields[0].span.start].partition(":")[2].strip(" \t")
    if not is_link_path(literal):
        return None
    return literal


def link_resolves(document: model.Document, name: str, content: snapshot.Content) -> bool:
    target = record_link(document, name)
    if target is None or target == document.path:
        return False
    entry = content.entry(target)
    return entry is not None and entry[0] in snapshot.REGULAR_MODES


def added_problems(path: str, raw: bytes, content: snapshot.Content) -> list[str]:
    """Return metadata problems in a newly added Markdown record."""
    try:
        _, text = corpus.split_bom(raw.decode("utf-8"))
    except UnicodeDecodeError:
        return ["source record is not valid UTF-8"]
    document = model.parse_front_matter(path, text)
    if not document.front_matter_closed:
        return ["source record requires closed front matter"]
    problems = []
    for name in ("title", "date", "origin", "synced"):
        value = document.scalar(name)
        if value is None or not value.strip():
            problems.append(f"source record requires {name}")
        elif name in {"date", "synced"} and dates.parse_date(value) is None:
            problems.append(f"source record {name} must be a YYYY-MM-DD date")
        elif sum(field.name == name for field in document.front_fields) > 1:
            problems.append(f"source record has duplicate {name}")
    supersedes = record_link(document, "supersedes")
    superseded_by = record_link(document, "superseded_by")
    if supersedes is not None and supersedes == superseded_by:
        problems.append("supersedes and superseded_by must not name the same record")
    for name in ("supersedes", "superseded_by"):
        if name in document.front and not link_resolves(document, name, content):
            problems.append(f"{name} must name another regular Markdown record under sources/")
    return problems
