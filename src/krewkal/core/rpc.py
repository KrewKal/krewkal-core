"""JSON-RPC 2.0 client over a Unix socket, one JSON object per line (docs/contracts/local-api.md).

Stdlib only, because the hook shim uses it. The server side lives in
``krewkal.daemon.server``.
"""

from __future__ import annotations

import itertools
import json
import socket
import time
from typing import Any

from krewkal.core.errors import ERROR_NUMBERS

MAX_MESSAGE = 1 << 20

ERROR_NAMES = {number: name for name, number in ERROR_NUMBERS.items()}

_ids = itertools.count(1)


class RpcError(Exception):
    """An error answer from the daemon, or a local failure mapped to a local API name."""

    def __init__(self, name: str, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.name = name
        self.message = message
        self.data = data or {}

    @property
    def number(self) -> int:
        """JSON-RPC error number for this name."""
        return ERROR_NUMBERS.get(self.name, ERROR_NUMBERS["internal"])

    def to_json(self) -> dict[str, Any]:
        """The JSON-RPC ``error`` member."""
        return {
            "code": self.number,
            "message": self.message,
            "data": {"code": self.name, **self.data},
        }


class DaemonUnreachableError(Exception):
    """The socket could not be reached or did not answer in time."""


def encode(message: dict[str, Any]) -> bytes:
    """Serialize one message as ASCII JSON plus a newline."""
    return json.dumps(message, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"


def call(
    path: str,
    method: str,
    params: dict[str, Any],
    *,
    connect_timeout: float = 0.1,
    total_timeout: float = 1.5,
) -> Any:
    """Send one request and return its ``result``.

    Raises ``DaemonUnreachableError`` when the socket is missing, refuses, or the answer does not
    arrive before ``total_timeout`` seconds; raises ``RpcError`` for an error answer or
    a malformed answer.
    """
    started = time.monotonic()
    request_id = next(_ids)
    payload = encode({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
    if len(payload) > MAX_MESSAGE:
        raise RpcError("too_large", "request exceeds 1 MiB")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(connect_timeout)
        try:
            sock.connect(path)
        except OSError as exc:
            reason = exc.strerror or exc
            raise DaemonUnreachableError(f"cannot connect to {path}: {reason}") from exc
        try:
            sock.settimeout(max(0.001, total_timeout - (time.monotonic() - started)))
            sock.sendall(payload)
            line = _read_line(sock, started, total_timeout)
        except (TimeoutError, OSError) as exc:
            raise DaemonUnreachableError(f"no answer from {path}: {exc}") from exc
    finally:
        sock.close()
    return _parse_response(line, request_id)


def _read_line(sock: socket.socket, started: float, total_timeout: float) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while True:
        remaining = total_timeout - (time.monotonic() - started)
        if remaining <= 0:
            raise TimeoutError("total timeout")
        sock.settimeout(remaining)
        chunk = sock.recv(65536)
        if not chunk:
            raise OSError("connection closed before a full answer")
        newline = chunk.find(b"\n")
        if newline >= 0:
            chunks.append(chunk[:newline])
            return b"".join(chunks)
        chunks.append(chunk)
        size += len(chunk)
        if size > MAX_MESSAGE:
            raise OSError("answer exceeds 1 MiB")


def _parse_response(line: bytes, request_id: int) -> Any:
    try:
        message = json.loads(line)
    except (ValueError, UnicodeDecodeError) as exc:
        raise RpcError("parse_error", "daemon answer is not JSON") from exc
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise RpcError("invalid_request", "daemon answer is not JSON-RPC 2.0")
    if message.get("id") != request_id:
        raise RpcError("invalid_request", "daemon answer has the wrong id")
    if "error" in message:
        error = message["error"]
        if not isinstance(error, dict):
            raise RpcError("internal", "malformed error")
        raw_data = error.get("data")
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        name = str(data.get("code") or ERROR_NAMES.get(error.get("code", 0), "internal"))
        details = {k: v for k, v in data.items() if k != "code"}
        raise RpcError(name, str(error.get("message", name)), details)
    if "result" not in message:
        raise RpcError("invalid_request", "daemon answer has no result")
    return message["result"]
