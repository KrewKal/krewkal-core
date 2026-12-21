"""Serve the local decider (docs/contracts/judge.md section 6, "Serve").

The daemon runs ``strands-decider serve <model> --revision <locked> --host 127.0.0.1
--port <free port>`` from the isolated venv as a child process with ``HF_HOME`` set,
``HF_HUB_OFFLINE=1``, ``DO_NOT_TRACK=1`` and no provider keys. Before serving, the weights
are re-hashed against the lock. It polls ``GET /health`` until ready (120 s), then checks
that the listening socket on the port belongs to its own child (macOS: ``lsof``; Linux:
``ss``, not yet verified on a live machine). Until both pass, :meth:`url` is None and posts
keep their rules result. The server is restarted with backoff if it exits, and stopped when
no run has used it for 30 minutes.
"""

from __future__ import annotations

import http.client
import logging
import platform
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from krewkal.integrations.decider.install import (
    DeciderError,
    DeciderPaths,
    minimal_env,
    verify_weights,
)

log = logging.getLogger("krewkal.decider")

READY_TIMEOUT_S = 120.0
IDLE_STOP_S = 30 * 60.0
BACKOFF_S = (1.0, 5.0, 30.0)

Spawn = Callable[[Sequence[str], Mapping[str, str]], "subprocess.Popen[bytes]"]
PortOwner = Callable[[int], set[int]]
Health = Callable[[int], bool]


def free_port() -> int:
    """A loopback port that was free a moment ago."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def port_owners(port: int) -> set[int]:
    """Pids listening on a TCP port (macOS ``lsof``, observed; Linux ``ss``, unverified)."""
    if platform.system() == "Darwin":
        argv = ["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"]
        try:
            out = subprocess.run(  # noqa: S603 - fixed argv
                argv, capture_output=True, text=True, timeout=5, check=False
            )
        except (OSError, subprocess.SubprocessError):
            return set()
        return {int(x) for x in out.stdout.split() if x.isdigit()}
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv
            ["ss", "-Hltnp", f"sport = :{port}"],  # noqa: S607 - ss lives in /usr/bin or /usr/sbin
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    pids: set[int] = set()
    for part in out.stdout.split("pid=")[1:]:
        digits = part.split(",", 1)[0]
        if digits.isdigit():
            pids.add(int(digits))
    return pids


def health(port: int) -> bool:
    """``GET /health`` answers 200."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/health")
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def default_spawn(argv: Sequence[str], env: Mapping[str, str]) -> subprocess.Popen[bytes]:
    """Start the server; its output goes to a log file the caller names in ``env``."""
    log_path = env.get("KREWKAL_DECIDER_LOG")
    child_env = {k: v for k, v in env.items() if k != "KREWKAL_DECIDER_LOG"}
    out = open(log_path, "ab") if log_path else subprocess.DEVNULL  # noqa: SIM115
    try:
        return subprocess.Popen(  # noqa: S603 - argv is built here
            list(argv),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        if not isinstance(out, int):
            out.close()


class DeciderServer:
    """One supervised decider process."""

    def __init__(  # noqa: PLR0913 - each seam is replaced in tests
        self,
        paths: DeciderPaths,
        *,
        environ: Mapping[str, str],
        spawn: Spawn = default_spawn,
        owners: PortOwner = port_owners,
        healthy: Health = health,
        clock: Callable[[], float] = time.monotonic,
        verify: Callable[[DeciderPaths], dict[str, Any]] = verify_weights,
        ready_timeout: float = READY_TIMEOUT_S,
    ) -> None:
        self.paths = paths
        self.environ = dict(environ)
        self.spawn = spawn
        self.owners = owners
        self.healthy = healthy
        self.clock = clock
        self.verify = verify
        self.ready_timeout = ready_timeout
        self.state = "stopped"
        self.error: str | None = None
        self.model: str | None = None
        self.port: int | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self.last_used = clock()
        self.restarts = 0
        self._lock = threading.RLock()

    def status(self) -> dict[str, Any]:
        """``judge.decider_status``."""
        with self._lock:
            out: dict[str, Any] = {"state": self.state}
            if self.port is not None:
                out["port"] = self.port
            if self.model is not None:
                out["model"] = self.model
            if self.process is not None:
                out["pid"] = self.process.pid
            if self.error:
                out["error"] = self.error
            return out

    def url(self) -> str | None:
        """The base URL while serving and owned; None otherwise. Marks the server used."""
        with self._lock:
            if self.state != "serving" or self.port is None:
                return None
            if self.process is None or self.process.poll() is not None:
                self.state, self.error = "error", "the server exited"
                return None
            self.last_used = self.clock()
            return f"http://127.0.0.1:{self.port}"

    def start(self) -> dict[str, Any]:
        """Verify the weights, start the server, wait for health and check the port owner."""
        with self._lock:
            if self.state == "serving" and self.url() is not None:
                return self.status()
            self._stop_process()
            try:
                lock = self.verify(self.paths)
            except DeciderError as exc:
                self.state, self.error = "error", exc.code
                raise
            self.model = str(lock["model"])
            self.port = free_port()
            env = minimal_env(self.paths, self.environ)
            env["HF_HUB_OFFLINE"] = "1"
            env["KREWKAL_DECIDER_LOG"] = str(self.paths.root / "serve.log")
            argv = [
                str(self.paths.server),
                "serve",
                self.model,
                "--revision",
                str(lock["revision"]),
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
            ]
            self.state, self.error = "starting", None
            self.process = self.spawn(argv, env)
            deadline = self.clock() + self.ready_timeout
            while self.clock() < deadline:
                if self.process.poll() is not None:
                    self.state, self.error = "error", "the server exited during start"
                    raise DeciderError("decider_start_failed", self.error)
                if self.healthy(self.port):
                    break
                time.sleep(0.5)
            else:
                self._stop_process()
                self.state, self.error = "error", "the server did not become healthy in time"
                raise DeciderError("decider_start_failed", self.error)
            if self.process.pid not in self.owners(self.port):
                self._stop_process()
                self.state, self.error = "error", "another process owns the decider port"
                raise DeciderError("decider_port_not_owned", self.error)
            self.state = "serving"
            self.last_used = self.clock()
            return self.status()

    def _stop_process(self) -> None:
        proc, self.process = self.process, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    def stop(self) -> dict[str, Any]:
        """Stop the server."""
        with self._lock:
            self._stop_process()
            self.state, self.port = "stopped", None
            return self.status()

    def supervise(self) -> None:
        """One supervision step: restart with backoff after an exit, stop when idle."""
        with self._lock:
            if self.state == "serving" and self.clock() - self.last_used >= IDLE_STOP_S:
                self.stop()
                return
            exited = self.process is not None and self.process.poll() is not None
            if self.state == "serving" and exited:
                delay = BACKOFF_S[min(self.restarts, len(BACKOFF_S) - 1)]
                self.restarts += 1
                time.sleep(delay)
                try:
                    self.start()
                except DeciderError as exc:
                    log.warning("decider restart failed: %s", exc.code)
