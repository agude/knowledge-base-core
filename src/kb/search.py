"""Search: query terms, field-weighted BM25 ranking with a qualification threshold, and excerpts.

Every function here takes values and returns values. The caller reads the
files, builds the units, and formats the output.
"""

import functools
import math
import re
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from kb.derivations import BASE_FORMS
from kb.footnotes import strip_reference_labels
from kb.meta import ArticleMeta
from kb.model import Document
from kb.stem import stem

STOPWORDS = frozenset(
    [
        "a",
        "about",
        "above",
        "after",
        "again",
        "against",
        "all",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "below",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "down",
        "during",
        "each",
        "few",
        "for",
        "from",
        "further",
        "had",
        "has",
        "have",
        "having",
        "he",
        "her",
        "here",
        "hers",
        "herself",
        "him",
        "himself",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "itself",
        "just",
        "me",
        "more",
        "most",
        "my",
        "myself",
        "of",
        "off",
        "on",
        "once",
        "only",
        "or",
        "other",
        "our",
        "ours",
        "ourselves",
        "out",
        "over",
        "own",
        "same",
        "she",
        "should",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "theirs",
        "them",
        "themselves",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "very",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "yours",
        "yourself",
        "yourselves",
        "s",
        "t",
        "d",
        "ll",
        "m",
        "o",
        "re",
        "ve",
        "y",
    ]
)
# Flags, dates, paths, numeric identifiers, and words, tried in that order. Flags come
# first, so "--no-verify" stays whole. A path needs a slash, so "nas.md" is a word and
# "knowledge/nas.md" is one token. A date comes before a numeric identifier, so
# "2026-10-26-notes" is a date and a word. A numeric identifier is two or more runs of
# [a-z0-9] joined by single "-" or "." with a digit among them, so "50-59" and
# "192.168.1.10" are one token, and "well-known" is two words. The lookahead requires
# that digit to be in the same chain of runs.
_FLAG = r"--[a-z0-9][a-z0-9_-]*"
_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_PATH = r"[a-z0-9_.-]*(?:/[a-z0-9_.-]+)+"
_NUMERIC = r"(?=(?:[a-z0-9]+[-.])*[a-z0-9]*[0-9])[a-z0-9]+(?:[-.][a-z0-9]+)+"
_WORD = r"[^\W_]+(?:'[^\W_]+)*"
TOKEN = re.compile("|".join([_FLAG, _DATE, _PATH, _NUMERIC, _WORD]))
# A flag's body keeps its old split: the same patterns without numeric identifiers.
_FLAG_BODY = re.compile("|".join([_FLAG, _DATE, _PATH, _WORD]))
_NUMERIC_ID = re.compile(_NUMERIC)
_DATE_ONLY = re.compile(_DATE)
_SEPARATOR = re.compile(r"[-.]")
TITLE_WEIGHT = 3.0
ALIAS_WEIGHT = 3.0
HEADING_WEIGHT = 2.0
BODY_WEIGHT = 1.0
K1 = 1.5
B = 0.75
EXCERPT_WIDTH = 80


@dataclass(frozen=True)
class Unit:
    """The searchable fields of one unit: a section, a top, or an evidence file."""

    title: tuple[str, ...]
    aliases: tuple[str, ...]
    headings: tuple[str, ...]
    body: tuple[str, ...]
    phrases: frozenset[str]


@dataclass(frozen=True)
class Candidate:
    """A curated unit: its fragment ("top" or an H2 key), its heading, and its unit."""

    fragment: str
    heading: str
    unit: Unit


@dataclass(frozen=True)
class Hit:
    """A unit that qualifies, by its position in the list ranked, and its score."""

    index: int
    score: float


@dataclass(frozen=True)
class _Profile:
    frequency: dict[str, float]
    length: float


@functools.cache
def _stem(token: str) -> str:
    """The stem of a plain English word, after the derivation lexicon.

    Flags, paths, numeric identifiers, and dates are returned unchanged. The
    result depends only on the token, and transcripts repeat most words many
    times, so the cache removes most of the stemming work.
    """
    if not (token.isascii() and token.isalpha()):
        return token
    return stem(BASE_FORMS.get(token, token))


def _scan(pattern: re.Pattern[str], text: str) -> list[str]:
    """The lowercase matches of pattern in text, with trailing dots removed."""
    return [match.group(0).rstrip(".") for match in pattern.finditer(text.lower())]


def _is_numeric(token: str) -> bool:
    """Whether a token is a numeric identifier. A date is not one."""
    return _NUMERIC_ID.fullmatch(token) is not None and _DATE_ONLY.fullmatch(token) is None


def tokenize(text: str) -> list[str]:
    """The lowercase tokens of text, stopwords included. A numeric identifier is one token."""
    return _scan(TOKEN, text)


def index_tokens(text: str) -> tuple[str, ...]:
    """The tokens a document is indexed under: its stems, and the parts of its identifiers.

    Stopwords are dropped. A flag such as --rename is indexed whole and also as the
    stem of each word in it, so a query for the word finds it. A numeric identifier such
    as 50-59 is indexed whole and also as each of its parts, so 50 and 59 find it too.
    """
    tokens: list[str] = []
    for token in tokenize(text):
        if token in STOPWORDS:
            continue
        if token.startswith("--"):
            tokens.append(token)
            words = _scan(_FLAG_BODY, token[2:])
            tokens.extend(_stem(word) for word in words if word not in STOPWORDS)
        elif _is_numeric(token):
            tokens.append(token)
            parts = _SEPARATOR.split(token)
            tokens.extend(_stem(part) for part in parts if part not in STOPWORDS)
        else:
            tokens.append(_stem(token))
    return tuple(tokens)


def query_terms(words: Sequence[str]) -> tuple[str, ...]:
    """The distinct terms of a query, in the order they first appear.

    Stopwords are dropped and the other words are stemmed the way documents are. A flag
    and a numeric identifier stay whole, so --rename and 50-59 are each one term.
    """
    tokens: list[str] = []
    for token in tokenize(" ".join(words)):
        if token in STOPWORDS:
            continue
        whole = token.startswith("--") or _is_numeric(token)
        tokens.append(token if whole else _stem(token))
    return tuple(dict.fromkeys(tokens))


def make_unit(
    title: str, aliases: Sequence[str], headings: Sequence[str], body: Sequence[str]
) -> Unit:
    """A unit from its title, aliases, headings, and body lines."""
    title_tokens = index_tokens(title)
    alias_tokens = [index_tokens(alias) for alias in aliases]
    heading_tokens = [index_tokens(heading) for heading in headings]
    phrases = {
        " ".join(tokens) for tokens in [title_tokens, *alias_tokens, *heading_tokens] if tokens
    }
    return Unit(
        title=title_tokens,
        aliases=tuple(token for tokens in alias_tokens for token in tokens),
        headings=tuple(token for tokens in heading_tokens for token in tokens),
        body=tuple(token for line in body for token in index_tokens(line)),
        phrases=frozenset(phrases),
    )


def article_candidates(document: Document) -> list[Candidate]:
    """The curated units of one article: its top when it has prose, and each H2 section."""
    title = document.title or ""
    aliases = ArticleMeta.read(document).aliases
    candidates: list[Candidate] = []
    top = _search_prose(document, document.body_start, document.top_end)
    if top:
        heading = document.h1 or title or PurePosixPath(document.path).stem
        unit = make_unit(title, aliases, document.top_headings, top)
        candidates.append(Candidate("top", heading, unit))
    for section in document.sections:
        if section.level != 2:
            continue
        subheadings = [child.heading for child in document.sections if child.parent == section.key]
        unit = make_unit(
            title,
            aliases,
            [section.heading, *subheadings],
            _search_prose(document, section.start, section.end),
        )
        candidates.append(Candidate(section.key, section.heading, unit))
    return candidates


def _search_prose(document: Document, start: int, end: int) -> list[str]:
    return [
        prose
        for line in document.prose(start, end, skip_footnotes=True)
        if (prose := strip_reference_labels(line)).strip()
    ]


def rank(
    units: Sequence[Unit],
    terms: Sequence[str],
    *,
    groups: Sequence[Hashable] | None = None,
    classes: Sequence[Hashable] | None = None,
    delta: float = 0.0,
    curated: bool = False,
) -> list[Hit]:
    """The units that qualify, best first. Ties keep their input order.

    A unit qualifies when it holds at least half of the distinct terms, rounded
    up, or when the whole query equals its title, an alias, or a heading.
    When a query term is absent from the curated corpus, a body-only match
    also needs half the query's inverse document frequency. Evidence keeps
    the count rule alone so a weak curated match can fall back to the archive.

    groups names the document each unit belongs to. Document frequency and the
    document count count distinct groups, so several units of one file count once.
    Without groups, each unit is its own document.

    classes names the length class of each unit. The average length is taken
    within each class, so units of different kinds do not normalize each other.
    Without classes, all units form one class.

    delta is the BM25+ lower bound (Lv and Zhai, 2011). A unit adds delta times the
    IDF of each query term it holds, so a term it lacks adds nothing. Its default,
    0, is plain BM25.
    """
    if not terms or not units:
        return []
    group_of = list(range(len(units))) if groups is None else list(groups)
    class_of = [0] * len(units) if classes is None else list(classes)
    if len(group_of) != len(units) or len(class_of) != len(units):
        raise ValueError("groups and classes must name one value per unit")
    profiles = [_profile(unit, terms) for unit in units]
    totals: dict[Hashable, float] = {}
    counts: dict[Hashable, int] = {}
    for profile, length_class in zip(profiles, class_of, strict=True):
        totals[length_class] = totals.get(length_class, 0.0) + profile.length
        counts[length_class] = counts.get(length_class, 0) + 1
    averages = {
        length_class: totals[length_class] / counts[length_class] or 1.0 for length_class in totals
    }
    holders: dict[str, set[Hashable]] = {}
    for group, profile in zip(group_of, profiles, strict=True):
        for term in profile.frequency:
            holders.setdefault(term, set()).add(group)
    documents = len(set(group_of))
    # The same smoothed BM25 weight is finite even for a missing term
    # (df = 0). Keep those terms in the coverage denominator.
    weights: dict[str, float] = {}
    for term in terms:
        df = len(holders.get(term, ()))
        weights[term] = math.log(1 + (documents - df + 0.5) / (df + 0.5))
    # Avoid suppressing useful partial matches when the whole vocabulary
    # exists in the corpus. A missing name makes token overlap less reliable.
    check_coverage = curated and any(term not in holders for term in terms)
    half_weight = math.fsum(weights.values()) / 2
    needed = math.ceil(len(terms) / 2)
    phrase = " ".join(terms)
    hits: list[Hit] = []
    for index, (unit, profile) in enumerate(zip(units, profiles, strict=True)):
        if len(profile.frequency) < needed and phrase not in unit.phrases:
            continue
        if check_coverage and phrase not in unit.phrases:
            matched = math.fsum(weights[t] for t in profile.frequency)
            if matched < half_weight and not any(
                t in unit.title or t in unit.aliases or t in unit.headings
                for t in profile.frequency
            ):
                continue
        norm = K1 * (1 - B + B * profile.length / averages[class_of[index]])
        score = 0.0
        for term, frequency in profile.frequency.items():
            idf = weights[term]
            score += idf * frequency * (K1 + 1) / (frequency + norm) + idf * delta
        hits.append(Hit(index, score))
    hits.sort(key=lambda hit: hit.score, reverse=True)
    return hits


def excerpt(lines: Sequence[str], terms: Sequence[str]) -> str:
    """The line that holds the most distinct terms, shortened around its first match."""
    wanted = frozenset(terms)
    best = ""
    best_count = 0
    for line in lines:
        count = len(wanted.intersection(index_tokens(line)))
        if count > best_count:
            best, best_count = line.strip(), count
    if not best:
        return clip(lines[0].strip(), EXCERPT_WIDTH) if lines else ""
    if len(best) <= EXCERPT_WIDTH:
        return best
    position = next(
        (
            match.start()
            for match in TOKEN.finditer(best.lower())
            if wanted.intersection(index_tokens(match.group(0)))
        ),
        0,
    )
    start = max(0, position - EXCERPT_WIDTH // 4)
    window = best[start : start + EXCERPT_WIDTH].strip()
    prefix = "..." if start else ""
    suffix = "..." if start + EXCERPT_WIDTH < len(best) else ""
    return prefix + window + suffix


def clip(text: str, width: int) -> str:
    """The text, or its first width - 3 characters and "..." when it is longer than width."""
    return text if len(text) <= width else text[: width - 3] + "..."


def _profile(unit: Unit, terms: Sequence[str]) -> _Profile:
    fields = (
        (unit.title, TITLE_WEIGHT),
        (unit.aliases, ALIAS_WEIGHT),
        (unit.headings, HEADING_WEIGHT),
        (unit.body, BODY_WEIGHT),
    )
    length = sum(weight * len(tokens) for tokens, weight in fields)
    frequency: dict[str, float] = {}
    for term in terms:
        count = sum(weight * tokens.count(term) for tokens, weight in fields)
        if count:
            frequency[term] = count
    return _Profile(frequency, length)
