"""Tests for this machine's host name."""

import re
import socket
import subprocess
from collections.abc import Sequence

import pytest

from kb import machine
from kb.errors import KbError


def scutil_prints(
    monkeypatch: pytest.MonkeyPatch, stdout: str, returncode: int = 0, stderr: str = ""
) -> list[Sequence[str]]:
    """Make scutil print stdout and stderr with returncode, and return the commands it ran."""
    commands: list[Sequence[str]] = []

    def run(command: Sequence[str], **_options: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", run)
    return commands


def scutil_raises(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def run(*_args: object, **_options: object) -> None:
        raise error

    monkeypatch.setattr(subprocess, "run", run)


def test_macos_uses_the_local_host_name_instead_of_the_network_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "Mac.localdomain")
    commands = scutil_prints(monkeypatch, "lawrence\n")

    assert machine.current_host("darwin") == "lawrence"
    assert commands == [["/usr/sbin/scutil", "--get", "LocalHostName"]]


def test_macos_uses_the_network_name_when_no_local_host_name_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "lawrence.local")
    scutil_prints(monkeypatch, "", returncode=1, stderr="LocalHostName: not set\n")
    assert machine.current_host("darwin") == "lawrence"


@pytest.mark.parametrize(
    ("stdout", "returncode", "stderr", "detail"),
    [
        (
            "",
            1,
            "SCDynamicStoreCopyLocalHostName() failed: No such key\n",
            "SCDynamicStoreCopyLocalHostName() failed: No such key",
        ),
        ("", 1, "", "exit status 1 and no name"),
        ("\n", 0, "", "exit status 0 and no name"),
        ("", 64, "usage: scutil\n", "usage: scutil"),
    ],
)
def test_macos_refuses_the_network_name_when_scutil_gives_no_name(
    monkeypatch: pytest.MonkeyPatch, stdout: str, returncode: int, stderr: str, detail: str
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "Mac.localdomain")
    scutil_prints(monkeypatch, stdout, returncode, stderr)
    with pytest.raises(KbError, match=re.escape(f"local host name with scutil: {detail}")):
        machine.current_host("darwin")


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError(2, "No such file or directory"),
        subprocess.TimeoutExpired(["/usr/sbin/scutil"], 10),
    ],
)
def test_macos_refuses_the_network_name_when_scutil_cannot_answer(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "Mac.localdomain")
    scutil_raises(monkeypatch, error)
    with pytest.raises(KbError, match="cannot read this machine's local host name"):
        machine.current_host("darwin")


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_other_platforms_use_the_network_name_up_to_its_first_dot(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "einstein.home.arpa")
    commands = scutil_prints(monkeypatch, "wrong\n")

    assert machine.current_host(platform) == "einstein"
    assert commands == []


@pytest.mark.parametrize(
    "name", ["M�&�U", "M\udcff&U", "", ".local", "my host", "tab\tname", "bell\x07"]
)
def test_a_name_that_cannot_stand_for_a_machine_is_refused(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: name)
    with pytest.raises(KbError, match="not a valid host name"):
        machine.current_host("linux")


@pytest.mark.parametrize("name", ["einstein", "DESKTOP-4F2A", "build_01", "-dash", "Café-PC"])
def test_printable_names_without_whitespace_are_host_names(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: name)
    assert machine.current_host("linux") == name
