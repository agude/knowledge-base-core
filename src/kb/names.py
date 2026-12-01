"""Names declared in knowledge page front matter."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from kb import corpus, model
from kb.model import Document


@dataclass(frozen=True)
class PageName:
    path: str
    text: str
    key: str
    line: int


def normalize(name: str) -> str:
    """Fold case and collapse whitespace for exact name comparisons."""
    return " ".join(name.casefold().split())


def declared(document: Document) -> Iterator[PageName]:
    """Yield each distinct name on a page, with its front matter line."""
    seen: set[str] = set()
    for field, values in (
        ("title", (document.title or "",)),
        ("aliases", document.items("aliases")),
    ):
        line = model.front_field_line(document, field) or 1
        for value in values:
            key = normalize(value)
            if key and key not in seen:
                seen.add(key)
                yield PageName(document.path, value, key, line)


def scan(root: Path, parsed: Mapping[str, Document] | None = None) -> Iterator[PageName]:
    """Read current knowledge page names, reusing documents already parsed."""
    for path in dict.fromkeys(corpus.markdown_files(root, "knowledge")):
        if not path.startswith("knowledge/"):
            continue
        document = parsed.get(path) if parsed is not None else None
        if document is None:
            document = model.parse_front_matter(
                path, corpus.decode_text((root / path).read_bytes())
            )
        yield from declared(document)
