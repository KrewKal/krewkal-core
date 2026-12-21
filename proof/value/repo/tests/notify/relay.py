"""A local stand-in for the mail relay, used by the notify tests."""

from __future__ import annotations

import socketserver
import threading


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        while True:
            head = self.rfile.readline()
            if not head:
                return
            to = head.decode().strip().removeprefix("MAIL ").strip()
            body = []
            while (line := self.rfile.readline().decode()) not in (".\n", ""):
                body.append(line[1:] if line.startswith("..") else line)
            ok = "@" in to
            self.server.received.append({"to": to, "body": "".join(body).rstrip("\n"), "ok": ok})
            self.wfile.write(b"250 OK\n" if ok else b"550 bad recipient\n")


class Relay(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, port: int):
        self.received: list[dict] = []
        super().__init__(("127.0.0.1", port), _Handler)


def start(port: int) -> Relay:
    srv = Relay(port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
