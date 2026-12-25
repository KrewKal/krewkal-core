"""macOS presence through LocalAuthentication (human-presence.md section 3.1).

The Swift helper in ``macos/krewkal_presence.swift`` is compiled with ``swiftc`` at
install time into ``$KREWKAL_HOME/bin/krewkal-presence``. The daemon:

- builds the helper when it is missing or its source changed (``ensure_helper``);
- pins the helper's SHA-256 when the daemon starts, and refuses a helper that changed
  afterwards;
- checks the helper against the build's trust mode (ADR 0032):

  - ``dev``: a development build also accepts an ad-hoc or unsigned helper, which
    ``doctor`` reports;
  - ``signed``: ``RELEASE_TEAM_ID`` is set, and the helper must carry a Developer ID
    Application signature from that team;
  - ``prerelease``: a release wheel built in CI ships the helper it built and pins its
    SHA-256 (``macos/release/helper.json``); only a helper with exactly that hash is
    accepted, and ``doctor`` and ``init`` say so;
  - ``unconfigured``: a release with neither refuses every helper.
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
# The Apple Developer ID team that signs release helpers (ADR 0032, docs/release.md).
# Unset until the founder turns on release signing; a release build with no team uses
# the hash-pinned pre-release helper if the wheel carries one, and refuses every helper
# otherwise.
RELEASE_TEAM_ID: str | None = None
# Written by the release workflow next to the helper it built; absent in a checkout.
RELEASE_DIR = "release"
MANIFEST_NAME = "helper.json"
PRERELEASE_LABEL = "pre-release: unsigned helper, hash-pinned"
_TEAM_ID = re.compile(r"[A-Z0-9]{10}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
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


def _release_file(name: str) -> Path | None:
    path = resources.files("krewkal.core.presence") / "macos" / RELEASE_DIR / name
    return Path(str(path)) if path.is_file() else None


def bundled_helper() -> Path | None:
    """The helper the release workflow built and put in the wheel, if there is one."""
    return _release_file(HELPER_NAME)


def prerelease_pin(manifest: Path | None = None) -> str | None:
    """The pinned SHA-256 of the pre-release helper, or ``None``.

    The pin counts only when the release workflow's manifest says ``prerelease``, the
    hash is well formed, and the helper was built from the Swift source in this package.
    """
    path = manifest if manifest is not None else _release_file(MANIFEST_NAME)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("mode") != "prerelease":
        return None
    sha = data.get("sha256")
    source = data.get("source_sha256")
    if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
        return None
    if source != hashlib.sha256(helper_source()).hexdigest():
        return None
    return sha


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


def install_bundled_helper(bundled: Path, dest: Path) -> Path:
    """Copy the wheel's helper to ``dest`` (mode 0700) unless it is already there."""
    if dest.is_file() and file_sha256(dest) == file_sha256(bundled):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=".kk-presence-", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(bundled.read_bytes())
        os.chmod(tmp, 0o700)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return dest


def ensure_helper(dest: Path, *, dev_build: bool | None = None) -> Path:
    """Put the helper in place.

    A release wheel that carries a helper built by the release workflow installs that
    helper, so its hash matches the pin. Otherwise, as in every development build, the
    helper is compiled when it is missing or was built from different source.
    """
    dev = is_dev_build() if dev_build is None else dev_build
    bundled = bundled_helper()
    if not dev and bundled is not None:
        return install_bundled_helper(bundled, dest)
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


def team_requirement(team_id: str) -> str:
    """The code requirement for a Developer ID Application signature from ``team_id``.

    It names Apple's Developer ID intermediate (``6.2.6``) and the Developer ID
    Application leaf (``6.1.13``) as well as the team, so a Mac App Store, development
    or ad-hoc signature from the same team does not pass.
    """
    if not _TEAM_ID.fullmatch(team_id):
        raise ValueError(f"not an Apple team id: {team_id!r}")
    return (
        "=anchor apple generic"
        " and certificate 1[field.1.2.840.113635.100.6.2.6] exists"
        " and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
        f' and certificate leaf[subject.OU] = "{team_id}"'
    )


def signature_state(
    helper: Path, *, team_id: str | None = None, codesign: str | None = None
) -> SignatureState:
    """Check the helper's signature, and the release team requirement when one is set.

    ``team_id`` defaults to ``RELEASE_TEAM_ID``.
    """
    team_id = RELEASE_TEAM_ID if team_id is None else team_id
    codesign = codesign or shutil.which("codesign")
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
    if team_id is None:
        return SignatureState(True, False, "ad-hoc or unverified signer")
    try:
        requirement = team_requirement(team_id)
    except ValueError:
        return SignatureState(True, False, "release team id is malformed")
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
    team_id: str | None = field(default_factory=lambda: RELEASE_TEAM_ID)
    prerelease_sha256: str | None = field(default_factory=prerelease_pin)
    codesign: str | None = None

    @property
    def method(self) -> str:
        """Recorded method name."""
        return "macos_local_auth"

    @property
    def trust_mode(self) -> str:
        """``dev``, ``signed``, ``prerelease`` or ``unconfigured`` (ADR 0032).

        A set release team always wins over a pre-release pin, so turning on signing
        cannot leave the unsigned path open.
        """
        if self.dev_build:
            return "dev"
        if self.team_id is not None:
            return "signed"
        if self.prerelease_sha256 is not None:
            return "prerelease"
        return "unconfigured"

    def trust_note(self) -> str:
        """One line for ``doctor`` and ``init`` saying which helpers this build accepts."""
        mode = self.trust_mode
        if mode == "dev":
            return "development build: unsigned helper accepted"
        if mode == "signed":
            return f"release: helper must be signed with Developer ID team {self.team_id}"
        if mode == "prerelease":
            return f"{PRERELEASE_LABEL} (sha256 {str(self.prerelease_sha256)[:16]}...)"
        return "release build with no signing team and no pinned helper: every helper refused"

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
        mode = self.trust_mode
        if mode == "prerelease":
            if file_sha256(self.helper) != self.prerelease_sha256:
                return (
                    "presence helper refused: this pre-release build accepts only the "
                    "hash-pinned helper it shipped with"
                )
        else:
            sig = signature_state(self.helper, team_id=self.team_id, codesign=self.codesign)
            if not sig.team_signed and mode != "dev":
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
