"""This machine's host name, which observations and harvest records carry as `host`.

Harvest state counts only the records whose host is this machine's, so the name must stay
the same from run to run.
"""

import socket
import subprocess
import sys

from kb.errors import KbError
from kb.observation import short_host
from kb.platform import MACOS

# By absolute path: /usr/sbin is missing from the PATH of some agent sandboxes and hooks.
LOCAL_HOST_NAME = ["/usr/sbin/scutil", "--get", "LocalHostName"]
SCUTIL_TIMEOUT_SECONDS = 10
# scutil exits 1 both when the name is unset and when the lookup fails; only this stderr
# line means unset (configd, scutil.tproj/prefs.c, get_LocalHostName).
SCUTIL_NOT_SET = "LocalHostName: not set"
REPLACEMENT_CHARACTER = "\N{REPLACEMENT CHARACTER}"


def current_host(platform: str | None = None) -> str:
    """This machine's host name up to its first dot.

    On macOS the network name follows DHCP and DNS (for example, `Mac.localdomain` on one
    network and `lawrence.local` on another), so the Sharing settings' local host name wins,
    and the network name is used only when no local host name is set. Raises KbError when
    scutil cannot answer, or when the name is empty or holds whitespace, control or
    undecodable characters. The platform defaults to this one.
    """
    if platform is None:
        platform = sys.platform
    name = _local_host_name() if platform == MACOS else None
    host = short_host(name or socket.gethostname())
    if not is_host_name(host):
        raise KbError(f"this machine's name {host!r} is not a valid host name")
    return host


def is_host_name(name: str) -> bool:
    """Whether name can stand for a machine: printable, without whitespace or U+FFFD.

    Lone surrogates, which stand for bytes that did not decode, are not printable.
    """
    return (
        bool(name)
        and name.isprintable()
        and not any(character.isspace() for character in name)
        and REPLACEMENT_CHARACTER not in name
    )


def _local_host_name() -> str | None:
    """The macOS local host name, or None when it is not set.

    Raises KbError when scutil cannot run, does not answer in time, fails, or prints no
    name, because falling back to the network name would give this machine a different host.
    """
    try:
        result = subprocess.run(
            LOCAL_HOST_NAME,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=SCUTIL_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise KbError(f"cannot read this machine's local host name with scutil: {error}") from None
    if result.returncode != 0 and result.stderr.strip() == SCUTIL_NOT_SET:
        return None
    name = result.stdout.strip()
    if result.returncode != 0 or not name:
        detail = result.stderr.strip() or f"exit status {result.returncode} and no name"
        raise KbError(f"cannot read this machine's local host name with scutil: {detail}")
    return name
