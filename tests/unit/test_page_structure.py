"""Section lookup and anchor mapping for structural page edits."""

from pathlib import Path

import pytest

from kb import model, page_structure
from kb.errors import KbError


def test_find_section_resolves_numbers_exact_names_and_unique_anchors() -> None:
    page = model.parse(
        "knowledge/source.md", "# Overview\n\n## Shared\n\n### Detail\n\n## Shared\n"
    )

    assert page_structure.find_section(page, "01.01") == page.sections[1]
    assert page_structure.find_section(page, "Detail") == page.sections[1]
    assert page_structure.find_section(page, "shared-1") == page.sections[2]
    with pytest.raises(KbError, match="ambiguous heading 'Shared'"):
        page_structure.find_section(page, "Shared")
    with pytest.raises(KbError, match="no section 'Absent'"):
        page_structure.find_section(page, "Absent")


def test_merge_maps_duplicate_headings_and_the_shifted_target_anchor(tmp_path: Path) -> None:
    source_path = "knowledge/source.md"
    target_path = "knowledge/target.md"
    source_text = "# Source\n\nLead.\n\n## Related\n\n[Old](#related) [Page](source.md).\n"
    target_text = "# Target\n\n[Related](#related) [Source](source.md).\n\n## Related\n"
    source = model.parse(source_path, source_text)
    target = model.parse(target_path, target_text)

    plan = page_structure.merge(source, source_text, target, target_text, None)

    assert dict(plan.edits(tmp_path)) == {
        target_path: (
            "# Target\n\n[Related](#related-1) [Source](#source).\n\n"
            "## Source\n\nLead.\n\n### Related\n\n[Old](#related) [Page](#source).\n\n"
            "## Related\n"
        )
    }


def test_extract_maps_an_empty_section_to_its_new_page(tmp_path: Path) -> None:
    source_path = "knowledge/source.md"
    destination = "knowledge/moved.md"
    text = "# Source\n\n[Jump](#moved)\n\n## Moved\n"
    source = model.parse(source_path, text)
    template = model.parse(destination, "# Moved\n\n## Related\n")

    plan = page_structure.extract(source, text, source.sections[0], template, "Summary.")

    assert dict(plan.edits(tmp_path))[source_path] == (
        "# Source\n\n[Jump](moved.md)\n\n## Moved\n\nSummary.\n\n[Read more](moved.md)\n"
    )
