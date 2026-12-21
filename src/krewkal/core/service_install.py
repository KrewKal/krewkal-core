"""Install ``krewkald`` as a user service: a LaunchAgent on macOS, a systemd user unit on
Linux (ADR 0003 decision 1).

Adapted from the earlier KrewKal agent (``krewkal_agent/service_install.py``); see
docs/PROVENANCE.md. Changes: the daemon starts through an absolute executable path with
umask 077; every argument is XML-escaped in the plist and quoted in the unit file; the
user's home and the command runner are parameters, so tests never touch the real
``~/Library/LaunchAgents``, ``~/.config/systemd`` or ``launchctl``; and there is an
uninstall path.

The macOS LaunchAgent runs in the person's GUI session, which the presence helper needs
(human-presence.md section 3.1).
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from krewkal.core.paths import KrewkalHome, atomic_write

LABEL = "dev.krewkal.krewkald"
UNIT_NAME = "krewkald.service"

Runner = Callable[[Sequence[str]], int]


def run_command(argv: Sequence[str]) -> int:
    """Run a service-manager command and return its exit code."""
    result = subprocess.run(list(argv), capture_output=True, check=False)  # noqa: S603
    return result.returncode


@dataclass(frozen=True)
class ServicePaths:
    """Where the service files go for one user home."""

    user_home: Path

    @property
    def launch_agent(self) -> Path:
        """macOS LaunchAgent plist."""
        return self.user_home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    @property
    def systemd_unit(self) -> Path:
        """systemd user unit."""
        return self.user_home / ".config" / "systemd" / "user" / UNIT_NAME


def daemon_command(home: KrewkalHome, executable: str | None = None) -> list[str]:
    """The absolute command line that starts the daemon for ``home``."""
    exe = executable or shutil.which("krewkald") or str(Path(sys.executable).parent / "krewkald")
    return [str(Path(exe).absolute()), "--foreground", "--home", str(home.root)]


def launchd_plist(home: KrewkalHome, executable: str | None = None) -> str:
    """The LaunchAgent plist text."""
    args = "".join(f"\n    <string>{escape(a)}</string>" for a in daemon_command(home, executable))
    log = escape(str(home.logs_dir / "krewkald.log"))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>{args}
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ProcessType</key>
  <string>Interactive</string>
  <key>StandardErrorPath</key>
  <string>{log}</string>
  <key>Umask</key>
  <integer>63</integer>
</dict>
</plist>
"""


def systemd_unit(home: KrewkalHome, executable: str | None = None) -> str:
    """The systemd user unit text."""
    cmd = " ".join(shlex.quote(a) for a in daemon_command(home, executable))
    return f"""[Unit]
Description=KrewKal local daemon

[Service]
ExecStart={cmd}
Restart=on-failure
UMask=0077

[Install]
WantedBy=default.target
"""


def install_service(  # noqa: PLR0913 - test seams are keyword-only
    home: KrewkalHome,
    *,
    user_home: Path | None = None,
    platform: str = sys.platform,
    runner: Runner = run_command,
    which: Callable[[str], str | None] = shutil.which,
    executable: str | None = None,
) -> str:
    """Install and start the daemon as a user service. Never raises: a machine without
    launchd or systemd (a container, WSL, a minimal distribution) gets a status the CLI
    turns into "start it with krewkald"."""
    paths = ServicePaths(user_home or Path.home())
    try:
        if platform == "darwin":
            if which("launchctl") is None:
                return "not available (no launchctl)"
            atomic_write(paths.launch_agent, launchd_plist(home, executable), mode=0o644)
            domain = f"gui/{os.getuid()}"
            runner(["launchctl", "bootout", domain, str(paths.launch_agent)])
            code = runner(["launchctl", "bootstrap", domain, str(paths.launch_agent)])
            return "launchd" if code == 0 else "launchd (load failed)"
        if platform.startswith("linux"):
            if which("systemctl") is None:
                return "not available (no systemctl)"
            atomic_write(paths.systemd_unit, systemd_unit(home, executable), mode=0o644)
            runner(["systemctl", "--user", "daemon-reload"])
            code = runner(["systemctl", "--user", "enable", "--now", UNIT_NAME])
            return "systemd" if code == 0 else "systemd (enable failed)"
    except (OSError, subprocess.SubprocessError) as exc:
        return f"not available ({type(exc).__name__})"
    return "unsupported platform"


def uninstall_service(
    *,
    user_home: Path | None = None,
    platform: str = sys.platform,
    runner: Runner = run_command,
    which: Callable[[str], str | None] = shutil.which,
) -> str:
    """Stop the service and remove its file. Never raises."""
    paths = ServicePaths(user_home or Path.home())
    try:
        if platform == "darwin":
            if which("launchctl") is not None and paths.launch_agent.exists():
                runner(["launchctl", "bootout", f"gui/{os.getuid()}", str(paths.launch_agent)])
            paths.launch_agent.unlink(missing_ok=True)
            return "removed"
        if platform.startswith("linux"):
            if which("systemctl") is not None and paths.systemd_unit.exists():
                runner(["systemctl", "--user", "disable", "--now", UNIT_NAME])
            paths.systemd_unit.unlink(missing_ok=True)
            return "removed"
    except (OSError, subprocess.SubprocessError) as exc:
        return f"not removed ({type(exc).__name__})"
    return "unsupported platform"
