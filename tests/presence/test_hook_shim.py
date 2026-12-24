"""The hook shim: normalization, answer formats, fail-closed and fail-open paths, kill files."""

from __future__ import annotations

import io
import json
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from krewkal.connectors.shim import main as shim
from krewkal.connectors.shim import render
from krewkal.connectors.shim.normalize import raw_events
from krewkal.core import governed
from krewkal.core.paths import KrewkalHome
from krewkal.core.runs import root_sha256
from krewkal.core.seams import MemoryRecordSink
from tests.presence.presence_helpers import (
    FIXTURES,
    Env,
    make_daemon,
    run_shim,
    schema_errors,
    serving,
    write_task,
)

POLICY_TABLE: dict[str, dict[str, str]] = {
    "claude_code": {
        "SessionStart": "context",
        "SubagentStart": "context",
        "PreToolUse": "policy",
        "PermissionRequest": "policy",
        "PostToolUse": "observe",
        "TaskCreated": "observe",
        "TaskCompleted": "observe",
        "TeammateIdle": "observe",
        "SubagentStop": "observe",
        "Stop": "observe",
    },
    "codex": {
        "SessionStart": "context",
        "SubagentStart": "observe",
        "SubagentStop": "observe",
        "PreToolUse": "policy",
        "PermissionRequest": "policy",
        "PostToolUse": "observe",
        "UserPromptSubmit": "observe",
        "Stop": "observe",
        "SessionEnd": "observe",
    },
    "cursor": {
        "beforeShellExecution": "policy",
        "beforeMCPExecution": "policy",
        "beforeReadFile": "policy",
        "preToolUse": "policy",
        "subagentStart": "policy",
        "postToolUse": "observe",
        "stop": "observe",
    },
    "kiro_cli": {
        "SessionStart": "context",
        "AgentSpawn": "context",
        "PreToolUse": "policy",
        "PermissionRequest": "policy",
        "PostToolUse": "observe",
        "SubagentStop": "observe",
        "SessionEnd": "observe",
    },
    "kiro_crew": {
        "PreToolUse": "policy",
    },
}


def _fixtures() -> list[tuple[str, str, Path]]:
    out = []
    for path in sorted(FIXTURES.glob("*/*.json")):
        out.append((path.parent.name, path.name.split(".")[0], path))
    return out


FIXTURE_IDS = [f"{t}-{p.stem}" for t, _, p in _fixtures()]
EXPECTED_TOOL_NAMES = {
    ("claude_code", "PreToolUse"): "shell",
    ("claude_code", "PreToolUse.subagent-edit"): "file_edit",
    ("claude_code", "PreToolUse.mcp"): "mcp",
    ("claude_code", "PermissionRequest"): "file_write",
    ("claude_code", "PostToolUse"): "file_read",
    ("codex", "PreToolUse"): "shell",
    ("codex", "PreToolUse.apply-patch"): "file_edit",
    ("cursor", "beforeShellExecution"): "shell",
    ("cursor", "beforeMCPExecution"): "mcp",
    ("cursor", "beforeReadFile"): "file_read",
    ("cursor", "preToolUse"): "file_write",
    ("kiro_cli", "PreToolUse"): "shell",
    ("kiro_cli", "PermissionRequest"): "file_write",
    ("kiro_cli", "PreToolUse.v3-subagent"): "subagent_spawn",
    ("claude_code", "PreToolUse.mcp-plugin"): "mcp",
    ("cursor", "preToolUse.mcp"): "mcp",
    ("kiro_crew", "PreToolUse"): "shell",
    ("kiro_crew", "PreToolUse.mcp"): "mcp",
}


def test_every_mapped_event_has_a_fixture() -> None:
    have = {(t, r) for t, r, _ in _fixtures()}
    for tool, table in POLICY_TABLE.items():
        for raw in table:
            assert (tool, raw) in have
            assert raw in raw_events(tool)


@pytest.mark.parametrize(("tool", "raw", "path"), _fixtures(), ids=FIXTURE_IDS)
def test_fixture_normalizes_to_a_valid_event(tool: str, raw: str, path: Path) -> None:
    from krewkal.connectors.shim.normalize import normalize

    event = normalize(tool, raw, POLICY_TABLE[tool][raw], path.read_bytes())
    assert schema_errors("hook-event", event) == []
    assert event["raw_event_name"] == raw
    expected = EXPECTED_TOOL_NAMES.get((tool, path.stem))
    if expected:
        assert event["tool_name"] == expected
    if tool == "claude_code":
        payload = json.loads(path.read_bytes())
        assert event["agent_id"] == payload.get("agent_id", "main")
    if tool == "cursor":
        assert event["session_id"] == "conv-42"
        assert "content" not in event.get("tool_input", {})


def test_cursor_mcp_and_read_details() -> None:
    from krewkal.connectors.shim.normalize import normalize

    mcp = normalize(
        "cursor",
        "beforeMCPExecution",
        "policy",
        (FIXTURES / "cursor/beforeMCPExecution.json").read_bytes(),
    )
    assert (mcp["mcp_server"], mcp["tool_input"]) == ("krewkal", {"subject": "hi"})
    read = normalize(
        "cursor", "beforeReadFile", "policy", (FIXTURES / "cursor/beforeReadFile.json").read_bytes()
    )
    assert "SECRET" not in json.dumps(read)
    assert read["tool_input"]["_krewkal_content_sha256"].startswith("sha256:")
    sub = normalize(
        "cursor", "subagentStart", "policy", (FIXTURES / "cursor/subagentStart.json").read_bytes()
    )
    assert (sub["agent_id"], sub["model"]) == ("sa-1", "m1")


def test_long_strings_are_cut_and_flagged() -> None:
    from krewkal.connectors.shim.normalize import MAX_STRING, normalize

    raw = json.dumps(
        {
            "session_id": "s",
            "cwd": "/w",
            "tool_name": "Bash",
            "tool_input": {"command": "x" * 20000},
        }
    )
    event = normalize("claude_code", "PreToolUse", "policy", raw.encode())
    assert event["truncated"] is True
    assert len(event["tool_input"]["command"]) == MAX_STRING
    assert schema_errors("hook-event", event) == []


def _norm(tool: str, name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    from krewkal.connectors.shim.normalize import normalize

    body = {"session_id": "s", "cwd": "/w", "tool_name": name, "tool_input": {}}
    body.update(payload or {})
    return normalize(tool, "PreToolUse", "policy", json.dumps(body).encode())


def test_claude_mcp_uses_the_top_level_server_field() -> None:
    event = _norm("claude_code", "mcp__plugin_x_y__echo", {"mcp_server": {"name": "plugin:x:y"}})
    assert (event["tool_name"], event["mcp_server"]) == ("mcp", "plugin:x:y")
    # Without the field, the name prefix is still read.
    assert _norm("claude_code", "mcp__krewkal__post")["mcp_server"] == "krewkal"
    # The field wins even when the name does not look like MCP.
    assert _norm("claude_code", "post", {"mcp_server": {"name": "s"}})["tool_name"] == "mcp"


def test_claude_agent_and_task_are_subagent_spawns() -> None:
    assert _norm("claude_code", "Agent")["tool_name"] == "subagent_spawn"
    assert _norm("claude_code", "Task")["tool_name"] == "subagent_spawn"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("execute_bash", "shell"),
        ("read_file", "file_read"),
        ("fs_write", "file_write"),
        ("str_replace", "file_edit"),
        ("web_fetch", "web_fetch"),
        ("invoke_sub_agent", "subagent_spawn"),
        ("mcp_kkglobal_recall", "mcp"),
        ("shell", "shell"),
        ("@kkglobal/recall", "mcp"),
        ("tool_load", "other"),
    ],
)
def test_kiro_cli_v2_and_v3_tool_names(name: str, expected: str) -> None:
    assert _norm("kiro_cli", name)["tool_name"] == expected


def test_kiro_cli_v3_mcp_server_is_not_guessed() -> None:
    assert "mcp_server" not in _norm("kiro_cli", "mcp_my_server_tool")
    assert _norm("kiro_cli", "@kkglobal/recall")["mcp_server"] == "kkglobal"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Write", "file_write"),
        ("Shell", "shell"),
        ("Read", "file_read"),
        ("Task", "subagent_spawn"),
        ("MCP:echo", "mcp"),
    ],
)
def test_cursor_tool_names(name: str, expected: str) -> None:
    from krewkal.connectors.shim.normalize import normalize

    body = {"conversation_id": "c", "cwd": "/w", "tool_name": name, "tool_input": {}}
    event = normalize("cursor", "preToolUse", "policy", json.dumps(body).encode())
    assert event["tool_name"] == expected


def test_kiro_crew_classifies_by_command_not_name() -> None:
    from krewkal.connectors.shim.normalize import normalize

    raw = (FIXTURES / "kiro_crew/PreToolUse.json").read_bytes()
    event = normalize("kiro_crew", "PreToolUse", "policy", raw)
    assert event["tool_name"] == "shell"
    assert event["tool_input"]["command"] == "echo plain > e.txt"
    assert (event["agent_id"], event["session_id"]) == ("5f5676f32efac5a2", "unknown")
    # A tool name that happens to look like a file tool is still a shell call when
    # tool_input carries a command.
    body = {"cwd": "/w", "tool_name": "fs_write", "tool_input": {"command": "rm -rf x"}}
    event = normalize("kiro_crew", "PreToolUse", "policy", json.dumps(body).encode())
    assert event["tool_name"] == "shell"


def test_kiro_crew_deny_and_fail_closed_use_exit_2() -> None:
    deny = render.policy_answer("kiro_crew", "PreToolUse", DENY)
    assert (deny.stdout, deny.stderr, deny.code) == ("", "No.\n", 2)
    assert render.fail_closed("kiro_crew").code == 2
    proceed = {**DENY, "outcome": "proceed"}
    assert render.policy_answer("kiro_crew", "PreToolUse", proceed) == render.Answer()


# -- answer formats -----------------------------------------------------------------------

DENY = {"schema": "krewkal.decision/1", "outcome": "deny", "reason": "No."}


def test_claude_and_codex_deny_format() -> None:
    for tool in ("claude_code", "codex"):
        answer = render.policy_answer(tool, "PreToolUse", DENY)
        assert answer.code == 0
        assert json.loads(answer.stdout) == {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "No.",
            }
        }


def test_cursor_and_kiro_deny_format() -> None:
    cursor = render.policy_answer("cursor", "beforeShellExecution", DENY)
    assert json.loads(cursor.stdout) == {
        "permission": "deny",
        "agent_message": "No.",
        "user_message": "No.",
    }
    kiro = render.policy_answer("kiro_cli", "PreToolUse", DENY)
    assert (kiro.stdout, kiro.stderr, kiro.code) == ("", "No.\n", 2)


def test_guide_and_confirm_render_as_deny_with_text() -> None:
    guide = {**DENY, "outcome": "guide", "reason": "Not here.", "feedback": "Use the board."}
    out = json.loads(render.policy_answer("claude_code", "PreToolUse", guide).stdout)
    assert out["hookSpecificOutput"]["permissionDecisionReason"] == "Not here. Use the board."
    confirm = {**DENY, "outcome": "confirm", "reason": "Waiting for apr_1."}
    assert "apr_1" in render.policy_answer("cursor", "preToolUse", confirm).stdout


def test_proceed_never_says_allow_to_claude_or_codex() -> None:
    proceed = {"schema": "krewkal.decision/1", "outcome": "proceed", "reason": ""}
    for tool in ("claude_code", "codex", "kiro_cli"):
        answer = render.policy_answer(tool, "PreToolUse", proceed)
        assert (answer.stdout, answer.stderr, answer.code) == ("", "", 0)
    assert json.loads(render.policy_answer("cursor", "preToolUse", proceed).stdout) == {
        "permission": "allow"
    }


def test_transform_on_a_hook_becomes_deny() -> None:
    answer = render.policy_answer("claude_code", "PreToolUse", {**DENY, "outcome": "transform"})
    assert render.TRANSFORM_REASON in answer.stdout


def test_context_formats() -> None:
    claude = render.context_answer("claude_code", "SessionStart", "Run is active.")
    assert json.loads(claude.stdout)["hookSpecificOutput"]["additionalContext"] == "Run is active."
    assert render.context_answer("kiro_cli", "SessionStart", "Hi").stdout == "Hi\n"
    assert render.context_answer("cursor", "x", "Hi").stdout == ""
    assert render.context_answer("claude_code", "SessionStart", "  ").stdout == ""


# -- fail closed and fail open, with the daemon down -------------------------------------


def _in_process(
    env: Env, tool: str, raw: str, path: str, data: bytes, **kw: str
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    args = [tool, raw, "--home", str(env.kk_home.root), "--path", path]
    environ = {"HOME": str(env.home), **kw}
    code = shim.run(args, io.BytesIO(data), out, err, environ)
    return code, out.getvalue(), err.getvalue()


def govern_everything(env: Env) -> None:
    """Mark ``/`` as a governed workspace, so every fixture ``cwd`` is governed (ADR 0031a)."""
    governed.write_marker(str(env.kk_home.root), root_sha256("/"))


@pytest.mark.parametrize(("tool", "raw", "path"), _fixtures(), ids=FIXTURE_IDS)
def test_daemon_down_in_a_governed_workspace(env: Env, tool: str, raw: str, path: Path) -> None:
    govern_everything(env)
    hook_path = POLICY_TABLE[tool][raw]
    code, out, err = _in_process(env, tool, raw, hook_path, path.read_bytes())
    if hook_path == "policy":
        assert code == 2
        if tool == "cursor":
            assert json.loads(out)["permission"] == "deny"
        else:
            assert render.FAIL_CLOSED_REASON in err
    else:
        assert (code, out, err) == (0, "", "")


@pytest.mark.parametrize(("tool", "raw", "path"), _fixtures(), ids=FIXTURE_IDS)
def test_daemon_down_outside_a_governed_workspace(
    env: Env, tool: str, raw: str, path: Path
) -> None:
    hook_path = POLICY_TABLE[tool][raw]
    code, out, err = _in_process(env, tool, raw, hook_path, path.read_bytes())
    assert code == 0
    assert render.FAIL_CLOSED_REASON not in out + err
    if hook_path != "policy":
        assert (out, err) == ("", "")
    elif tool == "cursor":
        assert json.loads(out)["permission"] == "allow"
    else:
        assert (out, err) == ("", "")


def test_policy_and_context_are_separate_paths_on_bad_input(env: Env) -> None:
    assert _in_process(env, "claude_code", "PreToolUse", "policy", b"{not json")[0] == 2
    assert _in_process(env, "claude_code", "SessionStart", "context", b"{not json") == (0, "", "")
    big = b"{" + b" " * (1 << 20) + b"}"
    assert _in_process(env, "claude_code", "PreToolUse", "policy", big)[0] == 2
    assert _in_process(env, "claude_code", "SessionStart", "context", big) == (0, "", "")


def test_unexpected_errors_fail_closed_on_policy_and_open_on_context(env: Env) -> None:
    """An uncaught exception exits 1, which Claude Code treats as a non-blocking error."""
    deep = b"[" * 50000 + b"]" * 50000
    raw = (
        b'{"session_id":"s","cwd":"/tmp","hook_event_name":"PreToolUse",'
        b'"tool_name":"mcp__x__y","tool_input":{"a":' + deep + b"}}"
    )
    code, _out, err = _in_process(env, "claude_code", "PreToolUse", "policy", raw)
    assert code == 2
    assert render.FAIL_CLOSED_REASON in err
    assert _in_process(env, "claude_code", "SessionStart", "context", raw) == (0, "", "")
    assert _in_process(env, "claude_code", "PostToolUse", "observe", raw) == (0, "", "")


def test_unknown_event_on_policy_path_fails_closed(env: Env) -> None:
    assert _in_process(env, "claude_code", "Mystery", "policy", b"{}")[0] == 2


def test_usage_errors_exit_two(env: Env) -> None:
    err = io.StringIO()
    assert shim.run(["claude_code", "PreToolUse"], io.BytesIO(b""), io.StringIO(), err, {}) == 2
    assert "usage" in err.getvalue()
    assert shim.run(["nope", "X", "--path", "policy"], io.BytesIO(b""), io.StringIO(), err, {}) == 2


def test_home_flag_ignores_environment(env: Env) -> None:
    assert shim.resolve_home("/a/b", {"KREWKAL_HOME": "/x/y"}) == "/a/b"
    assert shim.resolve_home(None, {"KREWKAL_HOME": "/x/y"}) == "/x/y"
    assert shim.resolve_home(None, {"HOME": "/h"}) == "/h/.krewkal"


def test_shim_uses_the_decision_socket() -> None:
    assert shim.socket_path("/k") == str(KrewkalHome(Path("/k")).decision_socket)


@contextmanager
def fake_daemon(path: Path, answer: bytes) -> Iterator[None]:
    """A socket that answers every line with ``answer``: a broken or hostile daemon."""
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(4)
    stop = threading.Event()

    def serve() -> None:
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except OSError:
                continue
            with conn:
                conn.recv(1 << 20)
                conn.sendall(answer)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
        server.close()
        path.unlink()


INVALID_ANSWERS = [
    b"garbage\n",
    b'{"jsonrpc":"2.0","id":1,"result":{"outcome":"allow"}}\n',
    b'{"jsonrpc":"2.0","id":1,"result":{"schema":"krewkal.decision/1","outcome":"yes"}}\n',
    b'{"jsonrpc":"2.0","id":1,"error":{"code":-32603,"message":"x","data":{"code":"internal"}}}\n',
    b"",
]


@pytest.mark.parametrize("answer", INVALID_ANSWERS)
def test_invalid_daemon_answers_fail_closed(env: Env, answer: bytes) -> None:
    govern_everything(env)
    payload = (FIXTURES / "claude_code/PreToolUse.json").read_bytes()
    with fake_daemon(env.kk_home.decision_socket, answer):
        code, _, err = _in_process(env, "claude_code", "PreToolUse", "policy", payload)
        assert code == 2
        assert render.FAIL_CLOSED_REASON in err
        ctx = _in_process(env, "claude_code", "SessionStart", "context", b"{}")
        assert ctx == (0, "", "")
    log = (env.kk_home.logs_dir / "shim.log").read_text()
    assert "policy claude_code PreToolUse" in log
    assert "fail-closed (governed workspace /)" in log


@pytest.mark.parametrize("answer", INVALID_ANSWERS)
def test_invalid_daemon_answers_do_not_block_outside_a_governed_workspace(
    env: Env, answer: bytes
) -> None:
    payload = (FIXTURES / "claude_code/PreToolUse.json").read_bytes()
    with fake_daemon(env.kk_home.decision_socket, answer):
        assert _in_process(env, "claude_code", "PreToolUse", "policy", payload) == (0, "", "")
    log = (env.kk_home.logs_dir / "shim.log").read_text()
    assert "policy claude_code PreToolUse" in log
    assert "ungoverned, allowed" in log


# -- kill files work without the daemon --------------------------------------------------


def _payload(env: Env, command: str = "ls") -> dict[str, Any]:
    return {
        "session_id": "s1",
        "cwd": str(env.workspace),
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }


@pytest.mark.parametrize("where", ["global", "workspace", "run"])
def test_kill_files_deny_without_daemon(env: Env, where: str) -> None:
    if where == "global":
        env.kk_home.kill_file.write_text("")
    elif where == "workspace":
        (env.workspace / ".krewkal").mkdir()
        (env.workspace / ".krewkal" / "KILL").mkdir()  # any file type counts
    else:
        run_dir = env.kk_home.runs_dir / "run_01JF8Z0A1B2C3D4E5F6G7H8J9K"
        run_dir.mkdir(parents=True)
        (run_dir / "workspace").write_text(str(env.workspace) + "\n")
        (run_dir / "KILL").write_text("")
    data = json.dumps(_payload(env)).encode()
    code, out, _ = _in_process(env, "claude_code", "PreToolUse", "policy", data)
    assert code == 0
    assert render.KILL_REASON in json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert _in_process(env, "claude_code", "SessionStart", "context", data) == (0, "", "")


def test_per_run_kill_file_for_another_workspace_does_not_apply(env: Env) -> None:
    run_dir = env.kk_home.runs_dir / "run_01JF8Z0A1B2C3D4E5F6G7H8J9K"
    run_dir.mkdir(parents=True)
    (run_dir / "workspace").write_text("/somewhere/else\n")
    (run_dir / "KILL").write_text("")
    governed.write_marker(str(env.kk_home.root), root_sha256(str(env.workspace)))
    code, _, err = _in_process(
        env, "claude_code", "PreToolUse", "policy", json.dumps(_payload(env)).encode()
    )
    assert code == 2  # daemon down in a governed workspace, not killed
    assert render.FAIL_CLOSED_REASON in err


# -- end to end through a real daemon, as hooks run it -----------------------------------


def test_end_to_end_with_daemon(env: Env) -> None:
    daemon = make_daemon(env)
    task = write_task(env)
    with serving(daemon, env.workspace):
        from tests.presence.presence_helpers import run_cli

        assert run_cli(env, ["run", "start", task]).returncode == 0
        ok = run_shim(env, "claude_code", "PreToolUse", "policy", _payload(env))
        assert (ok.returncode, ok.stdout, ok.stderr) == (0, "", "")
        bad = run_shim(
            env, "claude_code", "PreToolUse", "policy", _payload(env, "krewkal approve apr_1")
        )
        assert json.loads(bad.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
        ctx = run_shim(env, "claude_code", "SessionStart", "context", _payload(env))
        assert "is active" in json.loads(ctx.stdout)["hookSpecificOutput"]["additionalContext"]
        cursor = run_shim(
            env,
            "cursor",
            "beforeShellExecution",
            "policy",
            {"conversation_id": "c", "command": "krewkal run resume", "cwd": str(env.workspace)},
        )
        assert json.loads(cursor.stdout)["permission"] == "deny"
        observe = run_shim(env, "claude_code", "PostToolUse", "observe", _payload(env))
        assert (observe.returncode, observe.stdout) == (0, "")
    assert isinstance(daemon.records, MemoryRecordSink)
    decisions = daemon.records.of_type("decision")
    outcomes = [d["attrs"]["krewkal.decision.outcome"] for d in decisions]
    assert outcomes == ["proceed", "deny", "deny"]
    for record in decisions:
        assert "krewkal approve" not in json.dumps(record)


# -- stdout safety (ADR 0014): never non-JSON or partial stdout with exit 0 -------------------


def test_non_json_stdout_on_exit_0_becomes_a_fail_closed_deny() -> None:
    for tool in ("claude_code", "cursor", "codex"):
        bad = render.Answer(stdout="{not json")
        out = shim.checked_answer(tool, "policy", bad)
        assert (out.stdout, out.code) == ("", 2)
        assert out.stderr == render.FAIL_CLOSED_REASON + "\n"
    # A JSON array is valid JSON but not an answer object.
    assert shim.checked_answer("claude_code", "policy", render.Answer(stdout="[]")).code == 2
    # Off the policy path the answer is dropped instead (context fails open).
    dropped = shim.checked_answer("claude_code", "context", render.Answer(stdout="text"))
    assert dropped == render.Answer()


def test_plain_text_context_is_kept_where_the_tool_reads_it() -> None:
    for tool in ("codex", "kiro_cli"):
        answer = render.Answer(stdout="note\n")
        assert shim.checked_answer(tool, "context", answer) == answer


def test_valid_answers_pass_the_check_unchanged() -> None:
    for tool in ("claude_code", "codex"):
        deny = render.policy_answer(tool, "PreToolUse", DENY)
        assert shim.checked_answer(tool, "policy", deny) == deny
    allow = render.policy_answer("cursor", "preToolUse", {**DENY, "outcome": "proceed"})
    assert shim.checked_answer("cursor", "policy", allow) == allow


class _BrokenOut(io.StringIO):
    def flush(self) -> None:
        raise BrokenPipeError("reader went away")


def test_a_failed_stdout_write_on_the_policy_path_denies_with_exit_2() -> None:
    deny = render.policy_answer("claude_code", "PreToolUse", DENY)
    err = io.StringIO()
    assert shim.emit(deny, "policy", _BrokenOut(), err) == 2
    assert err.getvalue() == render.FAIL_CLOSED_REASON + "\n"
    allow = render.policy_answer("cursor", "preToolUse", {**DENY, "outcome": "proceed"})
    err = io.StringIO()
    assert shim.emit(allow, "policy", _BrokenOut(), err) == 2
    context = render.Answer(stdout="{}")
    assert shim.emit(context, "context", _BrokenOut(), io.StringIO()) == 0


def test_emit_writes_stdout_once_in_full() -> None:
    deny = render.policy_answer("claude_code", "PreToolUse", DENY)
    out, err = io.StringIO(), io.StringIO()
    assert shim.emit(deny, "policy", out, err) == 0
    assert out.getvalue() == deny.stdout
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert err.getvalue() == ""


def test_every_claude_answer_on_exit_0_is_a_json_object(env: Env) -> None:
    """End to end through the real shim process: daemon down, every Claude Code fixture,
    in a governed workspace (fail-closed) and outside one (no objection)."""
    for raw, path in POLICY_TABLE["claude_code"].items():
        proc = run_shim(
            env, "claude_code", raw, path, (FIXTURES / f"claude_code/{raw}.json").read_bytes()
        )
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")
    govern_everything(env)
    for raw, path in POLICY_TABLE["claude_code"].items():
        proc = run_shim(
            env, "claude_code", raw, path, (FIXTURES / f"claude_code/{raw}.json").read_bytes()
        )
        if proc.returncode == 0 and proc.stdout:
            assert isinstance(json.loads(proc.stdout), dict)
        if path == "policy":
            assert (proc.returncode, proc.stdout) == (2, "")
