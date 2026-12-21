"""Unix socket servers for the decision and admin sockets (local-api.md sections 1 and 2).

- Both sockets live in ``$KREWKAL_HOME/run/`` (0700) and are created mode 0600.
- Every connection's peer uid is read before any request and must equal the daemon's.
- Framing: JSON-RPC 2.0, one UTF-8 JSON object per line, at most 1 MiB per message; a
  longer line gets a ``too_large`` error and the connection is closed.
- One thread per connection; requests on one connection are answered in order.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import socketserver
import threading
from typing import Any

from krewkal.core.errors import ApiError
from krewkal.core.paths import KrewkalHome
from krewkal.core.peercred import peer_credentials
from krewkal.daemon.api import Daemon, SocketKind

MAX_MESSAGE = 1 << 20


def _response(request_id: Any, *, result: Any = None, error: ApiError | None = None) -> bytes:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
    if error is not None:
        body["error"] = error.to_jsonrpc()
    else:
        body["result"] = result
    return json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"


def handle_line(daemon: Daemon, line: bytes, socket_kind: SocketKind, pid: int | None) -> bytes:
    """Answer one request line."""
    try:
        message = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return _response(None, error=ApiError("parse_error", "Not valid JSON."))
    if (
        not isinstance(message, dict)
        or message.get("jsonrpc") != "2.0"
        or not isinstance(message.get("method"), str)
    ):
        return _response(None, error=ApiError("invalid_request", "Not a JSON-RPC 2.0 request."))
    request_id = message.get("id")
    try:
        result = daemon.dispatch(message["method"], message.get("params", {}), socket_kind, pid)
    except ApiError as exc:
        return _response(request_id, error=exc)
    except Exception:  # every error becomes a defined answer; callers deny on internal
        return _response(request_id, error=ApiError("internal", "Daemon error."))
    return _response(request_id, result=result)


class _Handler(socketserver.StreamRequestHandler):
    server: _SocketServer

    def handle(self) -> None:
        try:
            cred = peer_credentials(self.connection)
        except OSError:
            return
        if cred.uid != os.getuid():
            return
        while True:
            line = self.rfile.readline(MAX_MESSAGE + 1)
            if not line:
                return
            if len(line) > MAX_MESSAGE and not line.endswith(b"\n"):
                self.wfile.write(
                    _response(None, error=ApiError("too_large", "Message exceeds 1 MiB."))
                )
                return
            answer = handle_line(self.server.daemon, line, self.server.kind, cred.pid)
            self.wfile.write(answer)
            self.wfile.flush()


class _SocketServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, path: str, daemon: Daemon, kind: SocketKind) -> None:
        self.daemon = daemon
        self.kind: SocketKind = kind
        super().__init__(path, _Handler, bind_and_activate=False)

    def server_bind(self) -> None:
        old = os.umask(0o177)
        try:
            super().server_bind()
        finally:
            os.umask(old)
        os.chmod(str(self.server_address), 0o600)


def _clear_stale(path: str) -> None:
    """Remove a socket file nobody answers on; refuse if a daemon is live there."""
    if not os.path.exists(path):
        return
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.2)
    try:
        probe.connect(path)
    except OSError:
        os.unlink(path)
        return
    finally:
        probe.close()
    raise RuntimeError(f"a daemon is already listening on {path}")


class DaemonServer:
    """Serves both sockets until ``stop``."""

    def __init__(self, home: KrewkalHome, daemon: Daemon) -> None:
        home.ensure()
        self.home = home
        self.daemon = daemon
        self._servers: list[_SocketServer] = []
        self._threads: list[threading.Thread] = []
        for path, kind in ((home.decision_socket, "decision"), (home.admin_socket, "admin")):
            _clear_stale(str(path))
            server = _SocketServer(str(path), daemon, kind)  # type: ignore[arg-type]
            server.server_bind()
            server.server_activate()
            self._servers.append(server)

    def start(self) -> None:
        """Serve in background threads."""
        for server in self._servers:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self._threads.append(thread)

    def serve_forever(self) -> None:
        """Serve until ``stop`` is called from another thread or a signal handler."""
        self.start()
        for thread in self._threads:
            thread.join()

    def stop(self) -> None:
        """Stop serving and remove the sockets."""
        for server in self._servers:
            server.shutdown()
            server.server_close()
        for path in (self.home.decision_socket, self.home.admin_socket):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
