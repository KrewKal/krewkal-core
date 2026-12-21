"""macOS presence through LocalAuthentication (human-presence.md section 3.1).

The Swift helper in ``macos/krewkal_presence.swift`` is compiled with ``swiftc`` at
install time into ``$KREWKAL_HOME/bin/krewkal-presence``. The daemon:

- builds the helper when it is missing or its source changed (``ensure_helper``);
- pins the helper's SHA-256 when the daemon starts, and refuses a helper that changed
  afterwards;
- checks the code signature with ``codesign``. A release build requires the KrewKal
  Developer ID team; a development build also accepts an ad-hoc or unsigned helper,
  which ``doctor`` reports;
- requires the daemon to run in the person's GUI login session (``launchctl
  managername`` is ``Aqua``). Over SSH with no GUI session the method is unavailable.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from krewkal import __version__
from krewkal.core.presence.request import PresenceRequest
from krewkal.core.presence.results import Result

HELPER_NAME = "krewkal-presence"
SOURCE_NAME = "krewkal_presence.swift"
# The Apple Developer ID team that signs release helpers. Unset until release signing
# is set up (phase 6); a release build with no team refuses every helper.
RELEASE_TEAM_ID: str | None = None
_WORDS = {
    "ok": Result.OK,
    "cancelled": Result.CANCELLED,
    "failed": Result.FAILED,
    "unavailable": Result.UNAVAILABLE,
    "timeout": Result.TIMEOUT,
}


def is_dev_build() -> bool:
    """True for development builds, which may use an unsigned helper."""
    return "dev" in __version__


def helper_source() -> bytes:
    """The Swift source shipped in the package."""
    return (resources.files("krewkal.core.presence") / "macos" / SOURCE_NAME).read_bytes()


def file_sha256(path: Path) -> str:
    """Hex SHA-256 of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


class BuildError(Exception):
    """The helper could not be compiled."""


def build_helper(dest: Path, *, swiftc: str | None = None, timeout: float = 300.0) -> Path:
    """Compile the helper to ``dest`` (mode 0700) and ad-hoc sign it.

    Writes ``<dest>.source-sha256`` so ``ensure_helper`` can tell when the source changed.
    """
    compiler = swiftc or shutil.which("swiftc")
    if not compiler:
        raise BuildError("swiftc not found; install the Xcode command line tools")
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    source = helper_source()
    with tempfile.TemporaryDirectory(prefix="kk-presence-") as tmp:
        src = Path(tmp) / SOURCE_NAME
        src.write_bytes(source)
        out = Path(tmp) / HELPER_NAME
        cmd = [
            compiler,
            "-O",
            "-swift-version",
            "5",
            "-framework",
            "LocalAuthentication",
            "-o",
            str(out),
            str(src),
        ]
        proc = subprocess.run(  # noqa: S603  (fixed argument list)
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
        stale = _STALE_MODULEMAP.search(proc.stderr) if proc.returncode != 0 else None
        if stale:
            # Some Command Line Tools updates leave an old module.modulemap next to
            # bridging.modulemap, and every import fails. Hide the stale file with a
            # VFS overlay instead of asking the person to edit system files.
            overlay = _write_overlay(Path(tmp), stale.group(1))
            vfs = ["-vfsoverlay", str(overlay), "-Xcc", "-ivfsoverlay", "-Xcc", str(overlay)]
            proc = subprocess.run(  # noqa: S603  (fixed argument list)
                [*cmd[:1], *vfs, *cmd[1:]],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        if proc.returncode != 0:
            raise BuildError(f"swiftc failed: {proc.stderr.strip()[:2000]}")
        codesign = shutil.which("codesign")
        if codesign:
            subprocess.run(  # noqa: S603  (fixed argument list)
                [codesign, "--force", "--sign", "-", str(out)],
                capture_output=True,
                timeout=60,
                check=False,
            )
        out.chmod(0o700)
        os.replace(out, dest)
    marker = dest.with_name(dest.name + ".source-sha256")
    marker.write_text(hashlib.sha256(source).hexdigest() + "\n", encoding="ascii")
    marker.chmod(0o600)
    return dest


_STALE_MODULEMAP = re.compile(
    r"(/\S+/usr/include/swift/module\.modulemap):\d+:\d+: error: redefinition of module"
)


def _write_overlay(tmp: Path, stale: str) -> Path:
    empty = tmp / "empty.modulemap"
    empty.write_text("", encoding="ascii")
    overlay = tmp / "overlay.json"
    roots = [{"name": stale, "type": "file", "external-contents": str(empty)}]
    overlay.write_text(json.dumps({"version": 0, "roots": roots}), encoding="ascii")
    return overlay


def ensure_helper(dest: Path) -> Path:
    """Build the helper if it is missing or was built from different source."""
    marker = dest.with_name(dest.name + ".source-sha256")
    want = hashlib.sha256(helper_source()).hexdigest()
    have = marker.read_text(encoding="ascii").strip() if marker.is_file() else ""
    if not dest.is_file() or have != want:
        build_helper(dest)
    return dest


def gui_session() -> bool:
    """True when this process runs in a GUI login session (launchd ``Aqua``)."""
    try:
        proc = subprocess.run(
            ["/bin/launchctl", "managername"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.stdout.strip() == "Aqua"


@dataclass(frozen=True)
class SignatureState:
    """What ``codesign`` says about the helper."""

    valid: bool
    team_signed: bool
    detail: str


def signature_state(helper: Path) -> SignatureState:
    """Check the helper's signature, and the release team requirement when one is set."""
    codesign = shutil.which("codesign")
    if not codesign:
        return SignatureState(False, False, "codesign not found")
    proc = subprocess.run(  # noqa: S603  (fixed argument list)
        [codesign, "--verify", "--strict", str(helper)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        return SignatureState(False, False, "unsigned or invalid signature")
    if RELEASE_TEAM_ID is None:
        return SignatureState(True, False, "ad-hoc or unverified signer")
    requirement = (
        "=anchor apple generic and certificate leaf[subject.OU] = " + f'"{RELEASE_TEAM_ID}"'
    )
    team = subprocess.run(  # noqa: S603  (fixed argument list)
        [codesign, "--verify", "--strict", "-R", requirement, str(helper)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if team.returncode != 0:
        return SignatureState(True, False, "signed by a different team")
    return SignatureState(True, True, "signed by the KrewKal team")


@dataclass
class MacOSProvider:
    """Runs the helper and maps its one-word answer to a ``Result``."""

    helper: Path
    pinned_sha256: str | None = None
    dev_build: bool = field(default_factory=is_dev_build)
    require_gui: bool = True

    @property
    def method(self) -> str:
        """Recorded method name."""
        return "macos_local_auth"

    def pin(self) -> None:
        """Remember the helper's current hash; later changes make the method unavailable."""
        if self.helper.is_file():
            self.pinned_sha256 = file_sha256(self.helper)

    def unavailable_reason(self, request: PresenceRequest | None) -> str | None:
        """Why the helper cannot be used now."""
        if not self.helper.is_file():
            return "presence helper is not built"
        if self.pinned_sha256 is None or file_sha256(self.helper) != self.pinned_sha256:
            return "presence helper changed since the daemon started"
        sig = signature_state(self.helper)
        if not sig.team_signed and not self.dev_build:
            return f"presence helper signature rejected: {sig.detail}"
        if self.require_gui and not gui_session():
            return "no GUI login session"
        return None

    def check(self, request: PresenceRequest, reason: str, timeout: float) -> Result:
        """Show the prompt and wait at most ``timeout`` seconds (plus process overhead)."""
        try:
            proc = subprocess.run(  # noqa: S603  (fixed argument list)
                [str(self.helper), "--check"],
                input=reason.encode("ascii", "replace"),
                capture_output=True,
                timeout=timeout + 5,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return Result.TIMEOUT
        except OSError:
            return Result.UNAVAILABLE
        word = proc.stdout.decode("ascii", "replace").strip()
        result = _WORDS.get(word, Result.FAILED)
        # A helper that says ok must also exit 0; anything else is a failure.
        if result is Result.OK and proc.returncode != 0:
            return Result.FAILED
        return result

    def probe(self) -> bool:
        """Ask the helper whether the policy can be evaluated, without prompting."""
        try:
            proc = subprocess.run(  # noqa: S603  (fixed argument list)
                [str(self.helper), "--probe"], capture_output=True, timeout=10, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return proc.returncode == 0 and proc.stdout.strip() == b"available"
