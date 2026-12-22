"""Post addressing and run membership as real agents used them (ADR 0022).

In a factory run, 13 of 32 ``post`` calls by real agents failed: ``to`` left out of a
handoff, ``"run"`` or ``["run"]`` sent where a list or the run was meant, a quoted
``'"run"'``, and ``max_agents`` reached by sessions that had already ended.
"""

from __future__ import annotations

import io
from typing import Any

import pytest

from krewkal.core import rpc
from krewkal.core.errors import ApiError
from krewkal.mcp.server import McpServer, tool_definitions
from tests.board.board_helpers import Board
from tests.presence.presence_helpers import client, dispatch


def _in_process(board: Board) -> Any:
    def call(method: str, params: dict[str, Any], timeout: float) -> Any:
        try:
            return dispatch(board.daemon, method, params, "decision", 11)
        except ApiError as exc:
            raise rpc.RpcError(exc.code, exc.message, exc.data) from exc

    return call


def _server(board: Board, session: str = "s-1") -> McpServer:
    server = McpServer(
        tool="claude_code",
        cwd=str(board.env.workspace),
        session_id=session,
        agent_id="main",
        call=_in_process(board),
    )
    server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert server.registration is not None
    return server


def _post(server: McpServer, board: Board, **fields: Any) -> dict[str, Any]:
    args = {"task_id": board.task_id, "subject": "Proof gate passes", **fields}
    return server.call_tool("post", args)


def _error(result: dict[str, Any]) -> dict[str, Any]:
    assert result.get("isError") is True, result
    error: dict[str, Any] = result["structuredContent"]["error"]
    return error


@pytest.mark.parametrize("to", ["run", ["run"], '"run"', " run ", "RUN", '["run"]'])
def test_run_in_every_form_reaches_the_run(board: Board, to: Any) -> None:
    board.start()
    bob = board.register("bob")
    server = _server(board)
    result = _post(server, board, kind="status", to=to)
    assert "isError" not in result, result
    assert result["content"][0]["text"].endswith("to run.")
    assert board.inbox(bob)["items"][0]["to"] == ["run"]


@pytest.mark.parametrize("to", ["run", ["run"], '"run"', None])
def test_handoff_without_agents_says_how_to_find_them(board: Board, to: Any) -> None:
    board.start()
    server = _server(board)
    fields: dict[str, Any] = {"kind": "handoff"}
    if to is not None:
        fields["to"] = to
    error = _error(_post(server, board, **fields))
    assert error["code"] == "invalid_params"
    assert "run_status" in error["message"]
    assert "agent refs" in error["message"]


def test_handoff_with_a_json_encoded_list_is_read(board: Board) -> None:
    board.start()
    bob = board.register("bob")
    server = _server(board)
    result = _post(server, board, kind="handoff", to=f'["{bob.agent_ref}"]')
    assert "isError" not in result, result
    assert board.inbox(bob)["items"][0]["kind"] == "handoff"


def test_run_mixed_with_agents_is_refused_clearly(board: Board) -> None:
    board.start()
    bob = board.register("bob")
    server = _server(board)
    error = _error(_post(server, board, kind="status", to=["run", bob.agent_ref]))
    assert "not both" in error["message"]


def test_unknown_recipient_points_to_run_status(board: Board) -> None:
    board.start()
    server = _server(board)
    error = _error(_post(server, board, kind="handoff", to=["agt_01JF8Z1K2M3N4P5Q6R7S8T9V0W"]))
    assert "run_status" in error["message"]


def test_local_api_reads_the_same_forms(board: Board) -> None:
    board.start()
    alice = board.register("alice")
    bob = board.register("bob")
    assert board.post(alice, "one", to=["run"])["scan"] == "pass"
    assert board.post(alice, "two", to='"run"')["scan"] == "pass"
    assert len(board.inbox(bob)["items"]) == 2
    with pytest.raises(ApiError) as exc:
        board.post(alice, "three", kind="handoff", to="run")
    assert exc.value.code == "invalid_params"
    assert "run_status" in exc.value.message


def test_run_status_lists_member_agent_refs(board: Board) -> None:
    board.start()
    bob = board.register("bob")
    server = _server(board)
    status = server.call_tool("run_status", {})
    data = status["structuredContent"]
    refs = {m["agent_ref"] for m in data["members"]}
    assert refs == {bob.agent_ref, server.registration["agent_ref"]}  # type: ignore[index]
    assert all("session_id" not in m for m in data["members"])
    assert bob.agent_ref in status["content"][0]["text"]
    handoff = _post(server, board, kind="handoff", to=[bob.agent_ref])
    assert "isError" not in handoff


def test_post_tool_description_explains_addressing() -> None:
    post = next(t for t in tool_definitions() if t["name"] == "post")
    assert "run_status" in post["description"]
    assert "run_status" in post["inputSchema"]["properties"]["to"]["description"]
    assert "handoff" in post["inputSchema"]["properties"]["kind"]["description"]


# -- membership and max_agents ---------------------------------------------------------------


def test_hook_calls_do_not_create_memberships(board: Board) -> None:
    board.start()
    server = _server(board, session="claude-session-1")
    event = {
        "schema": "krewkal.hook_event/1",
        "event": "pre_tool",
        "path": "policy",
        "tool": "claude_code",
        "session_id": "claude-session-1",
        "agent_id": "main",
        "cwd": str(board.env.workspace),
        "tool_name": "shell",
        "tool_name_raw": "Bash",
        "tool_input": {"command": "ls"},
        "received_at": "2026-12-22T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }
    for _ in range(3):
        dispatch(
            board.daemon, "hook.decide", {"event": event, "client": client("shim")}, "decision"
        )
    run = board.admin("run.status", run_id=board.run["run_id"])
    assert len(run["members"]) == 1
    assert run["members"][0]["agent_ref"] == server.registration["agent_ref"]  # type: ignore[index]


def test_sequential_sessions_do_not_use_up_max_agents(board: Board) -> None:
    board.start("  caps:\n    max_agents: 2\n")
    for n in range(7):  # seven sessions one after another, as in the factory run
        server = _server(board, session=f"session-{n}")
        assert "isError" not in _post(server, board, kind="status")
        server.serve(io.BytesIO(b""), io.BytesIO())  # stdin closes: the session ended
        assert server.registration is None
    run = board.admin("run.status", run_id=board.run["run_id"])
    assert [m["status"] for m in run["members"]] == ["revoked"] * 7
    assert run["counters"]["agents"] == 7


def test_concurrent_sessions_still_hit_max_agents(board: Board) -> None:
    board.start("  caps:\n    max_agents: 2\n")
    board.register("a")
    board.register("b")
    with pytest.raises(ApiError) as exc:
        board.register("c")
    assert exc.value.code == "cap_exceeded"
    assert "2 active members of 2" in exc.value.message


def test_leave_revokes_only_the_callers_membership(board: Board) -> None:
    board.start()
    alice = board.register("alice")
    bob = board.register("bob")
    left = board.agent_call(alice, "agent.leave")
    assert left == {"agent_ref": alice.agent_ref, "status": "revoked"}
    with pytest.raises(ApiError) as exc:
        board.inbox(alice)
    assert exc.value.code == "token_revoked"
    assert board.inbox(bob)["items"] == []
    with pytest.raises(ApiError) as needs_token:
        dispatch(board.daemon, "agent.leave", {"client": client("mcp")}, "decision")
    assert needs_token.value.code == "token_invalid"
