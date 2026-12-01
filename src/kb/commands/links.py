"""kb links: show outgoing links and references to a knowledge page."""

import os
import sys
from collections.abc import Sequence
from pathlib import Path

from kb import args, corpus
from kb.args import Spec
from kb.context import load
from kb.errors import KbError
from kb.link_index import LinkIndex

WHO = "kb links"
SPEC = Spec(
    usage="links ARTICLE [--mentions]",
    summary=(
        "List the local links from ARTICLE and the knowledge pages that link to it.\n"
        "With --mentions, also show lines in other pages that name its title or aliases."
    ),
    switches=frozenset({"--mentions"}),
)


def run(words: Sequence[str]) -> int:
    """Print the page's links and, on request, text mentions."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if len(parsed.words) != 1:
        raise SPEC.usage_error()
    article = parsed.words[0]
    context = load(os.environ, sys.platform, Path.home())
    path = corpus.resolve_path(context.root, article, WHO)
    if path is None or not path.startswith("knowledge/") or not path.endswith(".md"):
        raise KbError(f"{WHO}: no knowledge article matches {article}")
    index = LinkIndex(context.root)
    if not index.has_page(path):
        raise KbError(f"{WHO}: no knowledge article matches {article}")

    lines = [f"{path}", "", "Outbound links:"]
    lines.extend(f"  {link.source} | {link.target}" for link in index.outbound(path))
    lines.extend(["", "Backlinks:"])
    lines.extend(f"  {link.source} | {link.target}" for link in index.inbound(path))
    if "--mentions" in parsed.switches:
        lines.extend(["", "Text mentions:"])
        lines.extend(
            f"  {mention.source} | {mention.text}" for mention in index.text_mentions(path)
        )
    sys.stdout.write("\n".join(lines) + "\n")
    return 0
