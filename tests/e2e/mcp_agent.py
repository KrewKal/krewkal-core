"""One agent session for end-to-end tests: a ``krewkal mcp`` process spoken to over stdio."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

from tests.e2e.journey import World


class McpAgent:
    """One agent session: a ``krewkal mcp`` process spoken to over stdio."""

    def __init__(self, world: World, name: str) -> None:
        self.name = name
        self._next_id = 0
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "krewkal",
                "mcp",
                "--tool",
                "claude_code",
                "--session-id",
                f"sess-{name}",
                "--agent-id",
                name,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=world.workspace,
            env=world.env,
        )
        init = self._request("initialize", {"protocolVersion": "2025-06-18"})
        assert "serverInfo" in init["result"], init
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        status = self.call("run_status")
        assert not status["isError"], status
        self.agent_ref: str = status["structuredContent"]["you"]["agent_ref"]
        self.task_id: str = status["structuredContent"]["task_id"]

    def _send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params})
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        assert line, f"{self.name}: MCP server closed stdout"
        reply: dict[str, Any] = json.loads(line)
        assert reply.get("id") == self._next_id, reply
        return reply

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        """One ``tools/call``; returns the result (``isError`` set on refusals)."""
        reply = self._request("tools/call", {"name": tool, "arguments": arguments})
        result: dict[str, Any] = reply["result"]
        result.setdefault("isError", False)
        return result

    def post(self, kind: str, subject: str, body: str, **extra: Any) -> dict[str, Any]:
        post = {"task_id": self.task_id, "kind": kind, "subject": subject, "body": body}
        return self.call("post", **post, **extra)

    def close(self) -> None:
        if self.proc.stdin is not None:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
