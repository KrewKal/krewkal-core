"""Checks and the launch spec for ``krewkal box run`` (docs/contracts/box.md sections 1 and 3).

The daemon checks the platform, the ``box`` binary and Box telemetry, writes the profile and
returns a :class:`Launch`: the exact argv, environment overrides and working folder. The CLI
then runs Box in the person's terminal with that environment, so an interactive agent works
as it does outside Box. KrewKal never bundles or links Box.

Telemetry is forced off three ways on every run, whatever the Box version (box.md
section 3): ``BOX_TELEMETRY=0`` and ``DO_NOT_TRACK=1`` in the child environment, and
``telemetry = false`` in ``installation.toml`` of the Box home KrewKal uses. Box 0.1.11 has no
``box telemetry`` command and no usage-telemetry client (observed); a build that has the
command must report telemetry off, or the run is refused.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from krewkal.core.paths import KrewkalHome, atomic_write, ensure_private_dir

MIN_BOX_VERSION = (0, 1, 11)
MAX_BOX_HOME_CHARS = 60
TELEMETRY_ENV: Mapping[str, str] = {"BOX_TELEMETRY": "0", "DO_NOT_TRACK": "1"}
NO_TELEMETRY_COMMAND = "unrecognized subcommand 'telemetry'"
CHECK_TIMEOUT_S = 10.0

Runner = Callable[[Sequence[str], Mapping[str, str]], "subprocess.CompletedProcess[str]"]


class BoxRefusalError(Exception):
    """A box.md section 1 refusal: ``code`` is the contract name."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Launch:
    """What the CLI runs: ``argv`` in ``cwd`` with ``env`` laid over its own environment."""

    argv: tuple[str, ...]
    env: Mapping[str, str]
    cwd: str
    box_home: str
    profile: str
    profile_sha256: str
    notes: tuple[str, ...] = field(default=())

    def to_json(self) -> dict[str, object]:
        """Local API form."""
        return {
            "argv": list(self.argv),
            "env": dict(sorted(self.env.items())),
            "cwd": self.cwd,
            "box_home": self.box_home,
            "profile": self.profile,
            "profile_sha256": self.profile_sha256,
            "notes": list(self.notes),
        }


def default_runner(argv: Sequence[str], env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    """Run a short Box command and capture its output."""
    return subprocess.run(  # noqa: S603 - argv is built here, never from agent input
        list(argv),
        env=dict(env),
        capture_output=True,
        text=True,
        timeout=CHECK_TIMEOUT_S,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def box_home_for(home: KrewkalHome) -> Path:
    """The Box home KrewKal uses: next to ``$KREWKAL_HOME``, never inside it.

    Observed on 0.1.11: the agent must exec the box shell from ``<box home>/runs/``, so a Box
    home inside ``$KREWKAL_HOME`` (which the profile denies) cannot start; one under
    ``/tmp`` fails containment setup; a long one exceeds the broker socket path limit.
    """
    root = home.root
    return root.with_name(root.name + "-box")


def check_platform(
    system: str | None = None, machine: str | None = None, mac_ver: str = ""
) -> None:
    """Apple silicon with macOS 15 or later, or Linux on ARM64 or x86-64."""
    system = system or platform.system()
    machine = (machine or platform.machine()).lower()
    if system == "Darwin":
        release = mac_ver or platform.mac_ver()[0]
        major = int(release.split(".")[0]) if release.split(".")[0].isdigit() else 0
        if machine == "arm64" and major >= 15:
            return
    elif system == "Linux" and machine in ("x86_64", "amd64", "aarch64", "arm64"):
        return
    raise BoxRefusalError(
        "box_unsupported_platform",
        "Strands Box runs on Apple silicon with macOS 15 or later, or on Linux (ARM64, x86-64).",
    )


def find_box(path_env: str | None, user_home: str) -> str:
    """The ``box`` binary: on ``PATH``, else Box's default install links."""
    found = shutil.which("box", path=path_env)
    if found:
        return os.path.realpath(found)
    for candidate in (
        os.path.join(user_home, ".local", "bin", "box"),
        os.path.join(user_home, ".box", "packages", "current", "box"),
    ):
        if os.access(candidate, os.X_OK):
            return os.path.realpath(candidate)
    raise BoxRefusalError(
        "box_missing",
        "The box command was not found. Install Strands Box (a preview) and try again.",
    )


def parse_version(text: str) -> tuple[int, int, int] | None:
    """``box 0.1.11`` to ``(0, 1, 11)``."""
    match = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", text)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def check_version(box: str, env: Mapping[str, str], runner: Runner = default_runner) -> str:
    """``box --version`` at or above :data:`MIN_BOX_VERSION`. Returns the version text."""
    try:
        done = runner([box, "--version"], env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BoxRefusalError("box_missing", f"box --version failed: {type(exc).__name__}") from exc
    version = parse_version(done.stdout or "")
    if done.returncode != 0 or version is None or version < MIN_BOX_VERSION:
        need = ".".join(str(n) for n in MIN_BOX_VERSION)
        raise BoxRefusalError("box_missing", f"KrewKal needs Strands Box {need} or later.")
    return ".".join(str(n) for n in version)


def prepare_box_home(box_home: Path) -> None:
    """Create the Box home (0700) and force ``telemetry = false`` in ``installation.toml``.

    Other keys in an existing file (Box's ``installation_id``) are kept.
    """
    if len(str(box_home)) > MAX_BOX_HOME_CHARS:
        raise BoxRefusalError(
            "box_unsupported_platform",
            f"The Box home {box_home} is longer than {MAX_BOX_HOME_CHARS} characters; Box's "
            "broker socket would not fit. Use a shorter KREWKAL_HOME.",
        )
    ensure_private_dir(box_home)
    box_home.chmod(0o700)
    install = box_home / "installation.toml"
    lines: list[str] = []
    if install.exists():
        for line in install.read_text(encoding="utf-8").splitlines():
            if not re.match(r"^\s*telemetry\s*=", line):
                lines.append(line)
    lines.append("telemetry = false")
    atomic_write(install, "\n".join(lines) + "\n", mode=0o600)


def child_env(box_home: Path, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment overrides for every Box process KrewKal starts."""
    env = dict(extra or {})
    env.update(TELEMETRY_ENV)
    env["BOX_HOME"] = str(box_home)
    return env


def check_telemetry(
    box: str, env: Mapping[str, str], box_home: Path, runner: Runner = default_runner
) -> str:
    """Refuse with ``box_telemetry_on`` unless every opt-out is in place.

    Returns ``off`` or ``no-client`` (a build without the telemetry command, such as 0.1.11).
    """
    for key, value in TELEMETRY_ENV.items():
        if env.get(key) != value:
            raise BoxRefusalError("box_telemetry_on", f"{key}={value} is not set for Box")
    if env.get("BOX_HOME") != str(box_home):
        raise BoxRefusalError("box_telemetry_on", "Box would not use KrewKal's Box home")
    try:
        saved = tomllib.loads((box_home / "installation.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise BoxRefusalError("box_telemetry_on", "installation.toml is unreadable") from exc
    if saved.get("telemetry") is not False:
        raise BoxRefusalError("box_telemetry_on", "installation.toml lacks telemetry = false")
    try:
        done = runner([box, "telemetry", "status"], env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BoxRefusalError("box_telemetry_on", "box telemetry status could not run") from exc
    output = f"{done.stdout or ''}\n{done.stderr or ''}".lower()
    if done.returncode != 0:
        if NO_TELEMETRY_COMMAND in output:
            return "no-client"
        raise BoxRefusalError("box_telemetry_on", "box telemetry status failed")
    if re.search(r"\b(off|disabled)\b", output) and not re.search(r"\b(on|enabled)\b", output):
        return "off"
    raise BoxRefusalError("box_telemetry_on", "box telemetry status does not report telemetry off")
