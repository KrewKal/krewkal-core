"""The mail relay's line protocol.

Client sends, per message:  `MAIL <to>\n`, the body with every line that starts with `.`
doubled to `..`, then a line with a single `.`. The relay answers `250 OK\n` when it accepts
the message, `550 <reason>\n` when it refuses it.
"""

from __future__ import annotations

import socket


def send_one(sock: socket.socket, to: str, body: str) -> bool:
    lines = [("." + ln) if ln.startswith(".") else ln for ln in body.split("\n")]
    payload = f"MAIL {to}\n" + "\n".join(lines) + "\n.\n"
    sock.sendall(payload.encode())
    reply = b""
    while not reply.endswith(b"\n"):
        chunk = sock.recv(1024)
        if not chunk:
            break
        reply += chunk
    return reply.startswith(b"250")
