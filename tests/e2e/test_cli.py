"""End-to-end tests for the entry point and the usage errors it owns."""

import tomllib
from pathlib import Path

import pytest

from .harness import Kb

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


@pytest.mark.parametrize("words", [(), ("-h",), ("--help",)], ids=["none", "short", "long"])
def test_no_arguments_and_both_help_flags_print_usage(kb: Kb, words: tuple[str, ...]) -> None:
    result = kb(*words)
    assert result.returncode == 0
    assert result.stdout.startswith("Usage: kb COMMAND [ARGS...]\n")
    assert result.stderr == ""


def test_help_lists_the_agent_commands(kb: Kb) -> None:
    lines = kb("--help").stdout.splitlines()
    for command in ("recall", "read", "map", "lint", "sync", "curate"):
        assert any(line.split()[:1] == [command] for line in lines)


def test_version_flag_prints_the_package_version(kb: Kb) -> None:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    result = kb("--version")
    assert result.returncode == 0
    assert result.stdout == f"kb {project['version']}\n"


def test_unknown_command_is_a_usage_error(kb: Kb) -> None:
    result = kb("nosuch")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "Unknown command: nosuch\n"


def test_unknown_option_before_the_command_is_a_usage_error(kb: Kb) -> None:
    result = kb("--bogus")
    assert result.returncode == 1
    assert result.stderr == "Unknown option: --bogus\n"


@pytest.mark.parametrize(
    ("words", "error"),
    [
        (("recall", "nas", "--limit"), "Option --limit must be a positive integer"),
        (("map", "--depth"), "Option --depth must be 1, 2, or 3"),
        (
            ("curate", "start", "--no-sync", "--max-bytes"),
            "curate: --max-bytes must be a nonnegative ASCII decimal integer",
        ),
    ],
    ids=["limit", "depth", "max-bytes"],
)
def test_a_number_with_too_many_digits_is_an_option_error(
    kb: Kb, words: tuple[str, ...], error: str
) -> None:
    result = kb(*words, "9" * 5000)

    assert (result.returncode, result.stdout, result.stderr) == (1, "", f"{error}\n")
