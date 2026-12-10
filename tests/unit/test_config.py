"""Tests for finding the content repository."""

import tomllib
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

import pytest

from kb import config
from kb.errors import KbError


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_kb_content_wins_over_the_config_file(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    root.mkdir()
    other = (tmp_path / "other").as_posix()
    config_path = write(tmp_path / "config.toml", f'content = "{other}"\n')
    assert config.content_root({"KB_CONTENT": str(root)}, config_path) == root.resolve()


def test_an_empty_kb_content_is_unset(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    root.mkdir()
    config_path = write(tmp_path / "config.toml", f'content = "{root.as_posix()}"\n')
    assert config.content_root({"KB_CONTENT": ""}, config_path) == root.resolve()


def test_the_config_file_supplies_the_root(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    root.mkdir()
    config_path = write(tmp_path / "config.toml", f'content = "{root.as_posix()}"\n')
    assert config.content_root({}, config_path) == root.resolve()


def test_no_setting_anywhere_names_the_config_file(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    with pytest.raises(KbError) as error:
        config.content_root({}, config_path)
    assert str(error.value) == (
        'knowledge base: no content repository; set KB_CONTENT or add content = "PATH" '
        f"to {config_path}"
    )


def test_a_kb_content_that_is_not_a_directory_is_reported(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(KbError, match=r"^knowledge base: content root is not a directory: "):
        config.content_root({"KB_CONTENT": str(missing)}, tmp_path / "config.toml")


def test_tilde_expands_in_kb_content(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "notes").mkdir()
    assert config.content_root({"KB_CONTENT": "~/notes"}, tmp_path / "x.toml") == (
        (tmp_path / "notes").resolve()
    )


def test_tilde_expands_in_the_config_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "notes").mkdir()
    config_path = write(tmp_path / "config.toml", 'content = "~/notes"\n')
    assert config.content_root({}, config_path) == (tmp_path / "notes").resolve()


def test_an_unreadable_config_file_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config_path = write(tmp_path / "config.toml", 'content = "x"\n')

    def deny(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_text", deny)
    with pytest.raises(KbError) as error:
        config.read_content_setting(config_path)
    assert str(error.value) == (
        f"knowledge base: cannot read config file {config_path}: Permission denied"
    )


def test_an_invalid_harvest_since_does_not_block_the_content_root(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    root.mkdir()
    config_path = write(
        tmp_path / "config.toml",
        f'content = "{root.as_posix()}"\nharvest_since = "not a date"\n',
    )
    assert config.content_root({}, config_path) == root.resolve()
    with pytest.raises(KbError) as error:
        config.read_harvest_since(config_path)
    assert str(error.value) == (
        f"knowledge base: invalid config file {config_path}: "
        "harvest_since must be a time-zone-aware TOML datetime"
    )


def test_a_missing_config_file_has_no_setting(tmp_path: Path) -> None:
    assert config.read_content_setting(tmp_path / "config.toml") is None


def test_harvest_since_is_optional_and_normalized_to_utc(tmp_path: Path) -> None:
    path = write(tmp_path / "config.toml", "harvest_since = 2026-10-26T05:00:00-07:00\n")
    assert config.read_harvest_since(path) == datetime(2026, 10, 26, 12, tzinfo=UTC)
    assert config.read_harvest_since(tmp_path / "missing.toml") is None
    assert config.parse_harvest_since("content = '/repo'\n", path) is None


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("harvest_since = 2026-10-26\n", "harvest_since must be a time-zone-aware TOML datetime"),
        ("harvest_since = 12\n", "harvest_since must be a time-zone-aware TOML datetime"),
        (
            'harvest_since = "2026-10-26T12:00:00Z"\n',
            "harvest_since must be a time-zone-aware TOML datetime",
        ),
        (
            "harvest_since = 2026-10-26T12:00:00\n",
            "harvest_since must be a time-zone-aware TOML datetime",
        ),
        ("harvest_since = \n", "invalid config file"),
    ],
)
def test_invalid_harvest_since_is_reported(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(KbError, match=message):
        config.parse_harvest_since(text, tmp_path / "config.toml")


def test_former_hosts_is_optional_and_read_as_a_set(tmp_path: Path) -> None:
    path = write(
        tmp_path / "config.toml", 'former_hosts = ["Mac.localdomain", "M\\ufffd&\\ufffdU"]\n'
    )
    assert config.read_former_hosts(path) == frozenset(
        {"Mac", "M\N{REPLACEMENT CHARACTER}&\N{REPLACEMENT CHARACTER}U"}
    )
    assert config.read_former_hosts(tmp_path / "missing.toml") == frozenset()
    assert config.parse_former_hosts("content = '/repo'\n", path) == frozenset()


@pytest.mark.parametrize(
    "text",
    [
        'former_hosts = "Mac"\n',
        "former_hosts = [1]\n",
        'former_hosts = [""]\n',
        'former_hosts = [".local"]\n',
    ],
)
def test_invalid_former_hosts_is_reported(tmp_path: Path, text: str) -> None:
    with pytest.raises(KbError, match="former_hosts must be a list of non-empty host names"):
        config.parse_former_hosts(text, tmp_path / "config.toml")


def test_invalid_toml_is_reported(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    with pytest.raises(KbError, match=r"^knowledge base: invalid config file "):
        config.parse_content_setting("content = \n", config_path)


def test_native_windows_path_is_normalized_before_toml_interpolation(tmp_path: Path) -> None:
    windows_path = PureWindowsPath(r"C:\Users\tester\Knowledge")
    config_path = tmp_path / "config.toml"

    with pytest.raises(KbError, match="invalid config file"):
        config.parse_content_setting(f'content = "{windows_path}"\n', config_path)

    normalized_path = windows_path.as_posix()
    assert config.parse_content_setting(f'content = "{normalized_path}"\n', config_path) == Path(
        normalized_path
    )


def test_config_path_parser_unescapes_quotes_and_backslashes(tmp_path: Path) -> None:
    windows_path = PureWindowsPath('C:/Users/tester/odd "name"/dir')
    escaped_path = str(windows_path).replace("\\", "\\\\").replace('"', '\\"')

    parsed = config.parse_content_setting(f'content = "{escaped_path}"\n', tmp_path / "config.toml")

    assert parsed is not None
    assert str(parsed) == str(windows_path)


def test_a_config_without_a_content_key_has_no_setting(tmp_path: Path) -> None:
    assert config.parse_content_setting("other = 1\n", tmp_path / "config.toml") is None


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("content = 3\n", "content must be a string"),
        ('content = ""\n', "content must not be empty"),
    ],
)
def test_a_bad_content_value_is_reported(tmp_path: Path, text: str, message: str) -> None:
    config_path = tmp_path / "config.toml"
    with pytest.raises(KbError) as error:
        config.parse_content_setting(text, config_path)
    assert str(error.value) == f"knowledge base: invalid config file {config_path}: {message}"


def test_set_harvest_since_preserves_bom_crlf_and_other_keys(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    text = '\ufeff# machine config\r\ncontent = "/content"\r\n[other]\r\nvalue = 1\r\n'
    moment = datetime(2026, 10, 26, 12, 0, 0, 987654, tzinfo=timezone(timedelta(hours=-7)))

    edited = config.set_harvest_since(text, moment, path)

    assert edited == (
        '\ufeff# machine config\r\ncontent = "/content"\r\n'
        "harvest_since = 2026-10-26T19:00:00Z\r\n[other]\r\nvalue = 1\r\n"
    )
    assert config.parse_content_setting(edited, path) == Path("/content")
    assert config.parse_harvest_since(edited, path) == datetime(2026, 10, 26, 19, tzinfo=UTC)


def test_set_harvest_since_keeps_an_existing_value(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    text = "harvest_since = 2026-10-26T05:00:00-07:00\n"

    assert config.set_harvest_since(text, datetime(2026, 10, 27, tzinfo=UTC), path) == text


@pytest.mark.parametrize(
    "text",
    [
        "harvest_since = 2026-10-26\n",
        "harvest_since = 12\n",
        'harvest_since = "2026-10-26T12:00:00Z"\n',
        "harvest_since = 2026-10-26T12:00:00\n",
    ],
)
def test_set_harvest_since_refuses_an_invalid_existing_value(tmp_path: Path, text: str) -> None:
    with pytest.raises(KbError, match="harvest_since must be a time-zone-aware TOML datetime"):
        config.set_harvest_since(text, datetime(2026, 10, 27, tzinfo=UTC), tmp_path / "config.toml")


def test_set_harvest_since_refuses_a_value_inside_a_table(tmp_path: Path) -> None:
    text = "[capture]\nharvest_since = 2026-10-26T12:00:00Z\n"

    with pytest.raises(KbError, match="harvest_since must be a top-level key"):
        config.set_harvest_since(text, datetime(2026, 10, 27, tzinfo=UTC), tmp_path / "config.toml")


def test_config_readers_accept_a_byte_order_mark(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    text = '\ufeffcontent = "/content"\nharvest_since = 2026-10-26T12:00:00Z\n'

    assert config.parse_content_setting(text, path) == Path("/content")
    assert config.parse_harvest_since(text, path) == datetime(2026, 10, 26, 12, tzinfo=UTC)


def test_set_harvest_since_inserts_before_a_bom_table(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    text = "\ufeff[other]\nvalue = 1\n"

    edited = config.set_harvest_since(text, datetime(2026, 10, 26, 12, tzinfo=UTC), path)

    assert edited == "\ufeffharvest_since = 2026-10-26T12:00:00Z\n[other]\nvalue = 1\n"


def test_set_harvest_since_inserts_before_a_table_after_a_nested_array(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    text = "x = [\n  [1, 2],\n]\n[t]\na = 1\n"

    edited = config.set_harvest_since(text, datetime(2026, 10, 26, 12, tzinfo=UTC), path)

    assert edited == "x = [\n  [1, 2],\n]\nharvest_since = 2026-10-26T12:00:00Z\n[t]\na = 1\n"
    parsed = tomllib.loads(edited)
    assert parsed.pop("harvest_since") == datetime(2026, 10, 26, 12, tzinfo=UTC)
    assert parsed == tomllib.loads(text)
