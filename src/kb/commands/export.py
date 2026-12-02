"""kb export: build a publishable Markdown tree from curated pages."""

import os
import sys
from collections.abc import Sequence
from pathlib import Path

from kb import args, config, export
from kb.args import Spec
from kb.platform import config_file

SPEC = Spec(
    usage="export DIR [--git-dir BARE] [--root CONTENT] [--commit SHA] [--force]",
    summary=(
        "Write a publishable tree containing knowledge/ and sources/ pages, generated indexes, "
        "open conflict notices, and recent page changes."
    ),
    valued=frozenset({"--git-dir", "--root", "--commit"}),
    switches=frozenset({"--force"}),
)


def run(words: Sequence[str]) -> int:
    """Run kb export and print the destination when the tree is complete."""
    parsed = args.parse(SPEC, words)
    if parsed.help:
        sys.stdout.write(SPEC.help_text())
        return 0
    if len(parsed.words) != 1:
        raise SPEC.usage_error()

    supplied_root = parsed.values.get("--root")
    settings_path = config_file(os.environ, sys.platform, Path.home())
    configured_root = (
        Path(os.environ["KB_CONTENT"]).expanduser()
        if os.environ.get("KB_CONTENT")
        else config.read_content_setting(settings_path)
    )
    if supplied_root is None:
        root = config.content_root(os.environ, settings_path)
    else:
        root = Path(supplied_root).expanduser()
    git_directory = (
        Path(parsed.values["--git-dir"]).expanduser() if "--git-dir" in parsed.values else None
    )
    destination = Path(parsed.words[0]).expanduser()
    protected_roots = () if configured_root is None else (configured_root.resolve(),)
    export.build(
        destination,
        root,
        git_directory,
        force="--force" in parsed.switches,
        protected_roots=protected_roots,
        commit_id=parsed.values.get("--commit"),
    )
    sys.stdout.write(f"Exported: {destination}\n")
    return 0
