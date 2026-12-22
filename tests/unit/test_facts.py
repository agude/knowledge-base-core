"""Permanent claims, owner identity and structural conflict detection."""

from dataclasses import replace
from pathlib import Path

import pytest

from kb import facts
from kb.errors import KbError


def record(index: int = 1) -> facts.Fact:
    return facts.Fact(
        f"20261222-{index:016x}",
        "2026-12-22",
        "20261222T020000-12345678",
        ("observations/archived/record.md#1",),
        "observed",
        "repo:example.org/team/project",
        "A claim.\n\nConditions apply.",
    )


def test_normalized_owner_excludes_credentials_and_distinguishes_forks() -> None:
    assert facts.normalize_origin("git@example.org:team/project.git") == record().target
    assert facts.normalize_origin("https://example.org/team/project/") == record().target
    assert facts.normalize_origin("ssh://git@EXAMPLE.org/team/project.git") == record().target
    assert facts.normalize_origin("https://example.org/fork/project") != record().target
    assert facts.normalize_origin("/local/project.git") is None


def test_duplicate_identity_and_noncanonical_records(tmp_path: Path) -> None:
    original = record()
    facts.publish(tmp_path, tmp_path / "private", original)
    assert facts.read(tmp_path, original.id) == original
    with pytest.raises(KbError, match="differs"):
        facts.publish(tmp_path, tmp_path / "private", replace(original, claim="Changed"))
    with pytest.raises(KbError, match="conflicting"):
        facts.validate_graph([original, original])
    with pytest.raises(KbError):
        facts.parse(original.render().replace("created:", "id:"))
    with pytest.raises(KbError):
        facts.read(tmp_path, "../escape")


def test_reject_invalid_fact_sources(tmp_path: Path) -> None:
    with pytest.raises(KbError):
        replace(record(), sources=("questions/open/example.md",)).validate()
    with pytest.raises(KbError, match="missing"):
        facts.validate_sources(tmp_path, record())


def test_cycle_and_competing_successors() -> None:
    a, b, c = record(), record(2), record(3)
    facts.validate_graph([a, replace(b, supersedes=a.id), replace(c, supersedes=b.id)])
    with pytest.raises(KbError, match="competing"):
        facts.validate_graph([a, replace(b, supersedes=a.id), replace(c, supersedes=a.id)])
    with pytest.raises(KbError, match="cycle"):
        facts.validate_graph([replace(a, supersedes=b.id), replace(b, supersedes=a.id)])
    with pytest.raises(KbError, match="canonical"):
        facts.validate_graph(
            [
                replace(a, outcome="duplicate", destination="fact:" + b.id),
                replace(b, outcome="duplicate", destination="fact:" + a.id),
            ]
        )
