"""A failed move restores the pages and manifest it has already replaced."""

from pathlib import Path

import pytest

from kb import page_move


def test_move_rolls_back_if_removing_the_old_page_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "old.md"
    new = tmp_path / "new.md"
    linking = tmp_path / "linking.md"
    manifest = tmp_path / "batch.json"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    original = {old: b"old", linking: b"link to old", manifest: b"old scope"}
    for path, data in original.items():
        path.write_bytes(data)
    unlink = Path.unlink

    def refuse_old(path: Path, missing_ok: bool = False) -> None:
        if path == old:
            raise PermissionError("cannot remove old page")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse_old)
    edits = [
        page_move.Edit(old, new, b"moved"),
        page_move.Edit(linking, linking, b"link to new"),
        page_move.Edit(manifest, manifest, b"expanded scope"),
    ]

    with pytest.raises(PermissionError, match="cannot remove old page"):
        page_move._apply(scratch, edits, old)

    assert not new.exists()
    assert {path: path.read_bytes() for path in original} == original
