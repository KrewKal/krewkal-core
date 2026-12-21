"""``krewkald``: the per-user daemon (ADR 0003).

``krewkald --home <path>`` creates the home layout with private modes, prepares the
presence mechanism (building the macOS helper with ``swiftc`` when it is missing), and
serves the decision and admin sockets until SIGTERM or SIGINT.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import sys
import threading
from collections.abc import Sequence
from types import FrameType

from krewkal.core.paths import KrewkalHome, atomic_write
from krewkal.core.presence.macos_auth import HELPER_NAME, BuildError, ensure_helper
from krewkal.core.presence.service import MemorySink, PresenceService, platform_provider
from krewkal.core.presence.testmode import scripted_result
from krewkal.daemon.api import Daemon
from krewkal.daemon.server import DaemonServer


def build_daemon(home: KrewkalHome) -> Daemon:
    """A daemon with the platform presence provider and an in-memory record sink."""
    records = MemorySink()
    if sys.platform == "darwin" and scripted_result(home.root) is None:
        (home.root / "bin").mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.suppress(BuildError, OSError):
            ensure_helper(home.root / "bin" / HELPER_NAME)
    presence = PresenceService(
        home=home.root, records=records, provider=platform_provider(home.root)
    )
    return Daemon(home=home, presence=presence, records=records)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the daemon in the foreground."""
    parser = argparse.ArgumentParser(prog="krewkald", description="KrewKal local daemon.")
    parser.add_argument("--home", help="KrewKal home (default $KREWKAL_HOME or ~/.krewkal)")
    args = parser.parse_args(argv)
    home = KrewkalHome.resolve(args.home)
    home.ensure()
    daemon = build_daemon(home)
    server = DaemonServer(home, daemon)
    atomic_write(home.pid_file, f"{os.getpid()}\n")
    stopping = threading.Event()

    def _stop(signum: int, frame: FrameType | None) -> None:
        stopping.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    server.start()
    try:
        while not stopping.wait(1.0):
            pass
    finally:
        server.stop()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(home.pid_file)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
