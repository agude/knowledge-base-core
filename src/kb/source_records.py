"""Create source records and enforce their publication immutability rule."""

from kb import model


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


def only_adds_superseded_by(previous: bytes, current: bytes) -> bool:
    """Whether current differs only by one new superseded_by front matter scalar."""
    try:
        previous_text = previous.decode("utf-8")
        current_text = current.decode("utf-8")
    except UnicodeDecodeError:
        return False
    previous_bom, previous_body = _split_bom(previous_text)
    current_bom, current_body = _split_bom(current_text)
    if previous_bom != current_bom:
        return False
    document = model.parse_front_matter("sources/record.md", previous_body)
    if not document.front_matter_closed or "superseded_by" in document.front:
        return False
    updated = model.parse_front_matter("sources/record.md", current_body)
    fields = [field for field in updated.front_fields if field.name == "superseded_by"]
    if (
        not updated.front_matter_closed
        or len(fields) != 1
        or fields[0].block
        or not updated.scalar("superseded_by")
    ):
        return False
    try:
        without_superseded_by = model.edit_front_matter_list(current_body, "superseded_by", ())
    except model.FrontMatterEditError:
        return False
    return previous_bom + without_superseded_by == previous_text


def _split_bom(text: str) -> tuple[str, str]:
    """Separate a leading byte order mark without changing the record text."""
    return ("\ufeff", text[1:]) if text.startswith("\ufeff") else ("", text)


def immutable_change(status: str, previous: bytes | None, current: bytes | None) -> str | None:
    """Return a V5 message when an existing record was deleted or changed improperly."""
    if previous is None:
        return None
    if status == "D" or current is None:
        return "V5: existing source records cannot be deleted"
    if not only_adds_superseded_by(previous, current):
        return "V5: existing source records allow only adding superseded_by"
    return None


def changed_paths(changes: list[tuple[str, str, str | None]]) -> frozenset[str]:
    """The existing source paths affected by edits, deletes, or renames."""
    paths: set[str] = set()
    for status, path, old_path in changes:
        if path.startswith("sources/") and status in {"M", "D", "T"}:
            paths.add(path)
        if status == "R" and old_path is not None and old_path.startswith("sources/"):
            paths.add(old_path)
    return frozenset(paths)
