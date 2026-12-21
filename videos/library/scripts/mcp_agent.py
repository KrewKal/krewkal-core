"""A scripted agent for the recorded clips: calls through the real ``krewkal mcp``.

    python mcp_agent.py <agent> post <kind> <subject> <body> [--to <agent>]
    python mcp_agent.py <agent> inbox

Each session starts ``krewkal mcp --tool claude_code`` with a fixed session and agent
id, so one agent keeps one membership across calls. It prints what the agent would read:
the tool result text, marked when the daemon refused the call. The words are typed by
the clip script, not written by a model.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any


def _session(agent: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """One MCP session: initialize, then one tools/call. Returns its result."""
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    ]
    out = subprocess.run(  # noqa: S603 - the krewkal under test, from PATH
        [  # noqa: S607
            "krewkal",
            "mcp",
            "--tool",
            "claude_code",
            "--session-id",
            f"s-{agent}",
            "--agent-id",
            agent,
        ],
        input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    replies = {r.get("id"): r for r in map(json.loads, out.splitlines())}
    result: dict[str, Any] = replies[2]["result"]
    return result


def _status(agent: str) -> dict[str, Any]:
    status: dict[str, Any] = _session(agent, "run_status", {})["structuredContent"]
    return status


def _task_id() -> str:
    """The run's task id from the person's ``krewkal run status``. A new MCP session cannot
    register while the run is paused, so it cannot read the id itself; a real agent tool
    keeps one MCP session open and already has it."""
    out = subprocess.run(
        ["krewkal", "--json", "run", "status"],  # noqa: S607 - the krewkal under test
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    return str(json.loads(out)["task"]["task_id"])


def main() -> None:
    agent, action, *rest = sys.argv[1:]
    if action == "post":
        kind, subject, body, *extra = rest
        args: dict[str, Any] = {
            "task_id": _task_id(),
            "kind": kind,
            "subject": subject,
            "body": body,
        }
        if extra[:1] == ["--to"]:
            args["to"] = [_status(extra[1])["you"]["agent_ref"]]
        result = _session(agent, "post", args)
    else:
        result = _session(agent, "inbox", {})
    text = "\n".join(c.get("text", "") for c in result.get("content", []))
    if result.get("isError"):
        print(f"\033[1;31m[{agent}] refused:\033[0m {text}")
    else:
        print(f"[{agent}] {text}")


if __name__ == "__main__":
    main()
