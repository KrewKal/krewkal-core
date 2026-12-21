"""Helpers that drive the daemon's board methods the way the MCP server and CLI do."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from krewkal.core.daemon import Daemon
from krewkal.core.seams import MemoryRecordSink
from krewkal.recorder.validate import attr_errors
from tests.presence.presence_helpers import Env, client, dispatch, write_task

ELEMENT = re.compile(r"<krewkal_post ([^>]*)>(.*?)</krewkal_post>", re.DOTALL)
ATTR = re.compile(r'(\w+)="([^"]*)"')


@dataclass
class Agent:
    """One registered agent and its token."""

    name: str
    agent_ref: str
    token: str


@dataclass
class Board:
    """A run on a serving daemon plus calls on its decision and admin sockets."""

    daemon: Daemon
    env: Env
    run: dict[str, Any] = field(default_factory=dict)

    def start(self, front: str = "") -> dict[str, Any]:
        """Start a run on a task file; ``front`` is the krewkal front matter body."""
        rel = write_task(self.env)
        if front:
            path = self.env.workspace / rel
            path.write_text(f"---\nkrewkal:\n  version: 1\n{front}---\n" + path.read_text())
        run: dict[str, Any] = self.admin(
            "run.start", workspace=str(self.env.workspace), task_path=rel
        )
        self.run = run
        return run

    @property
    def task_id(self) -> str:
        return str(self.run["task"]["task_id"])

    def admin(self, method: str, **params: Any) -> Any:
        return dispatch(self.daemon, method, {**params, "client": client("cli")}, "admin", 7)

    def agent_call(self, agent: Agent, method: str, **params: Any) -> Any:
        params = {**params, "client": client("mcp"), "agent_token": agent.token}
        return dispatch(self.daemon, method, params, "decision", 8)

    def register(self, name: str, tool: str = "claude_code") -> Agent:
        reg = dispatch(
            self.daemon,
            "agent.register",
            {
                "tool": tool,
                "session_id": f"sess-{name}",
                "reported_agent_id": name,
                "cwd": str(self.env.workspace),
                "client": client("mcp"),
            },
            "decision",
            9,
        )
        return Agent(name, reg["agent_ref"], reg["agent_token"])

    def post(self, agent: Agent, subject: str, body: str = "", **extra: Any) -> Any:
        post = {"task_id": self.task_id, "kind": "status", "subject": subject, **extra}
        if body:
            post["body"] = body
        return self.agent_call(agent, "post.create", post=post)

    def inbox(self, agent: Agent, **params: Any) -> Any:
        return self.agent_call(agent, "inbox.read", **params)

    def records(self, record_type: str) -> list[dict[str, Any]]:
        sink = self.daemon.records
        assert isinstance(sink, MemoryRecordSink)
        found = sink.of_type(record_type)
        for record in found:
            assert attr_errors(dict(record["attrs"])) == [], record
        return found

    def all_record_text(self) -> str:
        sink = self.daemon.records
        assert isinstance(sink, MemoryRecordSink)
        return json.dumps(sink.records)


def elements(text: str) -> list[tuple[dict[str, str], str]]:
    """The quoted post elements in a delivery text: (attributes, JSON body)."""
    return [(dict(ATTR.findall(head)), body.strip()) for head, body in ELEMENT.findall(text)]
