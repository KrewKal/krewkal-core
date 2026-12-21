"""Scripted presence results for automated tests only.

Tests need to drive presence-gated paths without a person. This mode must not be
something an agent can turn on for the person's real KrewKal home. It is used only when
every one of these holds for the daemon process:

1. ``KREWKAL_TEST_PRESENCE`` names a result (``ok``, ``cancelled``, ``failed``,
   ``unavailable`` or ``timeout``).
2. ``$HOME`` is not the account's real home directory from the password database, so a
   daemon serving the person's real home never qualifies.
3. The KrewKal home resolves inside ``$HOME`` and inside the system temporary directory.
4. ``$HOME/.krewkal-test-presence`` exists, is a regular file owned by this user with mode
   0600, and holds the SHA-256 of the resolved KrewKal home path, binding the marker to
   that one home.

Every check made in this mode is recorded with method ``test`` and ``doctor`` reports it,
so it cannot be confused with a real approval. Hooks written by ``krewkal connect`` always
point at the real home, which can never satisfy rule 2.
"""

from __future__ import annotations

import hashlib
import os
import pwd
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from krewkal.core.presence.request import PresenceRequest
from krewkal.core.presence.results import Result

ENV_NAME = "KREWKAL_TEST_PRESENCE"
MARKER_NAME = ".krewkal-test-presence"
_TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")  # noqa: S108


def marker_content(krewkal_home: Path) -> str:
    """What the marker file must hold for ``krewkal_home``."""
    return hashlib.sha256(os.fsencode(os.path.realpath(krewkal_home))).hexdigest()


def write_marker(user_home: Path, krewkal_home: Path) -> Path:
    """Create the marker. Only test fixtures call this."""
    marker = user_home / MARKER_NAME
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(marker_content(krewkal_home) + "\n")
    os.chmod(marker, 0o600)
    return marker


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _temp_roots() -> list[str]:
    roots = {os.path.realpath(tempfile.gettempdir())}
    roots.update(os.path.realpath(r) for r in _TEMP_ROOTS if os.path.isdir(r))
    return sorted(roots)


def scripted_result(  # noqa: PLR0911
    krewkal_home: Path, env: Mapping[str, str] | None = None
) -> Result | None:
    """The scripted result if every rule holds, else ``None``."""
    source = os.environ if env is None else env
    wanted = source.get(ENV_NAME, "")
    try:
        result = Result(wanted)
    except ValueError:
        return None
    user_home = source.get("HOME", "")
    if not user_home:
        return None
    try:
        real_home = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return None
    home_real = os.path.realpath(user_home)
    if home_real == os.path.realpath(real_home):
        return None
    kk_real = os.path.realpath(krewkal_home)
    if not _inside(kk_real, home_real):
        return None
    if not any(_inside(kk_real, root) for root in _temp_roots()):
        return None
    marker = Path(home_real) / MARKER_NAME
    try:
        info = marker.lstat()
    except OSError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        return None
    if marker.read_text(encoding="ascii").strip() != marker_content(krewkal_home):
        return None
    return result


@dataclass
class ScriptedProvider:
    """Returns the scripted result. Constructed only after ``scripted_result`` agreed."""

    result: Result
    prompts: int = 0

    @property
    def method(self) -> str:
        """Recorded method name."""
        return "test"

    def unavailable_reason(self, request: PresenceRequest | None) -> str | None:
        """``unavailable`` is scripted like any other result."""
        return "scripted unavailable" if self.result is Result.UNAVAILABLE else None

    def check(self, request: PresenceRequest, reason: str, timeout: float) -> Result:
        """Count the prompt and return the scripted result."""
        self.prompts += 1
        return self.result
