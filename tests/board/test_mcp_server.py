"""The stdio MCP server (mcp-tools.md): schemas, protocol, errors, and a live session."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from krewkal.core import rpc
from krewkal.core.errors import ApiError
from krewkal.core.schemas import inlined, validator
from krewkal.mcp.server import McpServer, tool_definitions
from tests.board.board_helpers import Board
from tests.presence.presence_helpers import ROOT, dispatch

MCP_DOC = ROOT / "docs" / "contracts" / "mcp-tools.md"


def _doc_input(section: str) -> Any:
    text = MCP_DOC.read_text(encoding="utf-8")
    part = text.split(f"## {section}", 1)[1]
    block = re.search(r"\*\*Input:\*\*\s*```json\n(.*?)```", part, re.DOTALL)
    assert block is not None, section
    return json.loads(block.group(1))


@pytest.mark.parametrize(("name", "section"), [("inbox", "3."), ("keep", "4."), ("recall", "5.")])
def test_input_schemas_match_the_contract(name: str, section: str) -> None:
    tools = {t["name"]: t for t in tool_definitions()}
    assert tools[name]["inputSchema"] == _doc_input(section)


def test_tool_list_and_post_schema_is_self_contained() -> None:
    tools = {t["name"]: t for t in tool_definitions()}
    assert sorted(tools) == ["inbox", "keep", "post", "recall", "run_status"]
    for tool in tools.values():
        assert tool["outputSchema"]["type"] == "object"
        Draft202012Validator.check_schema(tool["inputSchema"])
    post = tools["post"]["inputSchema"]
    assert "$ref" not in json.dumps(post)
    assert post == inlined("post", "post_input")
    reference = validator("post", "post_input")
    local = Draft202012Validator(post)
    samples: list[Any] = [
        {"task_id": "task_3f9a1c2b7d4e", "kind": "status", "subject": "ok"},
        {"task_id": "task_3f9a1c2b7d4e", "kind": "handoff", "subject": "x", "to": "run"},
        {"task_id": "task_3f9a1c2b7d4e", "kind": "blocked", "subject": "x"},
        {"task_id": "task_3f9a1c2b7d4e", "kind": "status", "subject": "x", "author": "a"},
        {"task_id": "bad", "kind": "status", "subject": "x"},
        {
            "task_id": "task_3f9a1c2b7d4e",
            "kind": "status",
            "subject": "x",
            "attachments": [{"type": "commit", "ref": "abc"}],
        },
    ]
    for sample in samples:
        assert local.is_valid(sample) == reference.is_valid(sample), sample


def _unreachable(method: str, params: dict[str, Any], timeout: float) -> Any:
    raise rpc.DaemonUnreachableError("no daemon")


def _server(call: Any, tool: str = "claude_code", cwd: str = "/") -> McpServer:
    return McpServer(tool=tool, cwd=cwd, session_id="s-1", agent_id="main", call=call)


def test_initialize_answers_with_the_daemon_down_and_tools_say_so() -> None:
    server = _server(_unreachable)
    started = time.monotonic()
    reply = server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "x"}}
    )
    assert time.monotonic() - started < 25
    assert reply is not None
    assert reply["result"]["serverInfo"]["name"] == "krewkal"
    assert reply["result"]["protocolVersion"] == "2025-06-18"
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    result = server.call_tool("inbox", {})
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "daemon_unavailable"


def _reply(server: McpServer, message: dict[str, Any]) -> dict[str, Any]:
    reply = server.handle(message)
    assert reply is not None
    return reply


def test_protocol_errors() -> None:
    server = _server(_unreachable)
    assert _reply(server, {"jsonrpc": "2.0", "id": 2, "method": "nope"})["error"]["code"] == -32601
    unknown = _reply(
        server, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "approve"}}
    )
    assert unknown["error"]["code"] == -32602
    assert _reply(server, {"jsonrpc": "2.0", "id": 4, "method": "ping"})["result"] == {}
    bad = server.call_tool("inbox", {"limit": 500})
    assert bad["isError"] is True
    assert bad["structuredContent"]["error"]["code"] == "invalid_params"


def _in_process(board: Board) -> Any:
    def call(method: str, params: dict[str, Any], timeout: float) -> Any:
        try:
            return dispatch(board.daemon, method, params, "decision", 11)
        except ApiError as exc:
            raise rpc.RpcError(exc.code, exc.message, exc.data) from exc

    return call


def test_tools_end_to_end_against_the_daemon(board: Board) -> None:
    board.start()
    bob = board.register("bob")
    server = _server(_in_process(board), cwd=str(board.env.workspace))
    init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None
    assert server.registration is not None
    me = server.registration["agent_ref"]

    status = server.call_tool("run_status", {})
    assert status["structuredContent"]["state"] == "active"
    assert status["structuredContent"]["you"]["agent_ref"] == me
    assert status["structuredContent"]["channels"] == ["board"]
    assert status["structuredContent"]["scope_write"] == ["**"]

    with_author = server.call_tool(
        "post",
        {"task_id": board.task_id, "kind": "status", "subject": "x", "author": bob.agent_ref},
    )
    assert with_author["isError"] is True
    assert with_author["structuredContent"]["error"]["code"] == "invalid_params"

    posted = server.call_tool(
        "post",
        {"task_id": board.task_id, "kind": "handoff", "subject": "tests", "to": [bob.agent_ref]},
    )
    assert "isError" not in posted
    assert posted["content"][0]["text"].startswith("Posted post_")
    assert board.inbox(bob)["items"][0]["from"] == me

    board.post(bob, "reply", "Tests added for the IDN cases.")
    inbox = server.call_tool("inbox", {})
    assert inbox["structuredContent"]["items"][0]["from"] == bob.agent_ref
    assert inbox["content"][0]["text"].count("</krewkal_post>") == 1

    kept = server.call_tool(
        "keep",
        {"task_id": board.task_id, "title": "Notes", "sections": {"key_facts": ["A fact."]}},
    )
    assert kept["structuredContent"]["status"] == "proposed"
    assert server.call_tool("recall", {})["structuredContent"]["items"] == []

    board.admin("run.kill", run_id=board.run["run_id"])
    after = server.call_tool("run_status", {})
    assert after["structuredContent"]["state"] == "killed"
    refused = server.call_tool("inbox", {})
    assert refused["structuredContent"]["error"]["code"] == "token_revoked"


def test_run_status_without_a_run(board: Board) -> None:
    server = _server(_in_process(board), cwd=str(board.env.workspace))
    result = server.call_tool("run_status", {})
    assert result["structuredContent"] == {"run_id": None, "state": "none"}
    assert server.call_tool(
        "post", {"task_id": "task_000000000000", "kind": "status", "subject": "x"}
    )["structuredContent"]["error"]["code"] == ("run_not_found")


def test_stdio_session_in_a_subprocess(board: Board) -> None:
    board.start()
    lines = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "run_status"}},
    ]
    stdin = "".join(json.dumps(m) + "\n" for m in lines) + "not json\n"
    proc = subprocess.run(
        [sys.executable, "-m", "krewkal", "mcp", "--tool", "claude_code", "--session-id", "s9"],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=board.env.workspace,
        env=board.env.environ(),
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [r.get("id") for r in replies] == [1, 2, 3, None]
    assert len(replies[1]["result"]["tools"]) == 5
    status = replies[2]["result"]["structuredContent"]
    assert status["run_id"] == board.run["run_id"]
    assert replies[3]["error"]["code"] == -32700
    assert proc.stdout.isascii()


def test_cli_help_lists_mcp_and_board() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "krewkal", "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=Path(ROOT),
    )
    assert "board" in proc.stdout
    assert "mcp" in proc.stdout
