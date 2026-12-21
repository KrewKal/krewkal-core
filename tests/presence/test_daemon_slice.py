"""Daemon slice: run lifecycle with presence, kill latching, approvals, sockets."""

from __future__ import annotations

import json
import os
import socket
import stat
from datetime import timedelta
from typing import Any

import pytest

from krewkal.core import rpc
from krewkal.core.errors import ApiError
from krewkal.daemon.api import Daemon
from krewkal.policy.outcomes import Confirm, Match, Severity
from tests.presence.presence_helpers import (
    Env,
    StepClock,
    client,
    make_daemon,
    schema_errors,
    serving,
    write_task,
)


def _start(daemon: Daemon, env: Env, task: str | None = None) -> dict[str, Any]:
    task = task or write_task(env)
    run: dict[str, Any] = daemon.dispatch(
        "run.start",
        {"workspace": str(env.workspace), "task_path": task, "client": client()},
        "admin",
        123,
    )
    return run


def _hook(daemon: Daemon, env: Env, command: str = "ls", **tool_input: Any) -> dict[str, Any]:
    event = {
        "schema": "krewkal.hook_event/1",
        "event": "pre_tool",
        "path": "policy",
        "tool": "claude_code",
        "session_id": "s1",
        "agent_id": "main",
        "cwd": str(env.workspace),
        "tool_name": "shell",
        "tool_name_raw": "Bash",
        "tool_input": {"command": command, **tool_input},
        "received_at": "2026-12-21T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }
    result: dict[str, Any] = daemon.dispatch(
        "hook.decide", {"event": event, "client": client("shim")}, "decision", 9
    )
    assert schema_errors("decision", result) == []
    return result


def _call(
    daemon: Daemon, method: str, kind: str = "cli", sock: str = "admin", **params: Any
) -> Any:
    return daemon.dispatch(method, {**params, "client": client(kind)}, sock, 1)  # type: ignore[arg-type]


def test_run_start_needs_presence_and_validates(env: Env) -> None:
    daemon = make_daemon(env)
    run = _start(daemon, env)
    assert schema_errors("run", run) == []
    assert run["started_by"]["presence"] == "os_auth"
    assert run["task"]["title"] == "Build it"
    checked = daemon.records.of_type("presence.checked")
    assert checked[0]["attrs"]["action"] == "run_start"
    assert checked[0]["attrs"]["peer_pid"] == 123
    stored = json.loads((env.kk_home.runs_dir / run["run_id"] / "run.json").read_text())
    assert stored == run
    mode = stat.S_IMODE((env.kk_home.runs_dir / run["run_id"] / "run.json").stat().st_mode)
    assert mode == 0o600


@pytest.mark.parametrize(
    ("scripted", "code"), [("cancelled", "presence_failed"), ("unavailable", "presence_required")]
)
def test_run_start_without_presence_changes_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch, scripted: str, code: str
) -> None:
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", scripted)
    daemon = make_daemon(env)
    with pytest.raises(ApiError) as exc:
        _start(daemon, env)
    assert exc.value.code == code
    assert not list(env.kk_home.runs_dir.glob("run_*"))


def test_second_run_in_workspace_or_on_same_task_is_refused(env: Env) -> None:
    daemon = make_daemon(env)
    _start(daemon, env)
    with pytest.raises(ApiError) as exc:
        _start(daemon, env)
    assert exc.value.code == "run_exists"
    other = env.base / "ws2"
    other.mkdir()
    (other / "t.code-task.md").write_text((env.workspace / "tasks/build.code-task.md").read_text())
    with pytest.raises(ApiError) as exc:
        daemon.dispatch(
            "run.start",
            {"workspace": str(other), "task_path": "t.code-task.md", "client": client()},
            "admin",
            1,
        )
    assert exc.value.code == "run_exists"


def test_task_outside_workspace_is_invalid(env: Env) -> None:
    outside = env.base / "elsewhere.md"
    outside.write_text("# x\n")
    with pytest.raises(ApiError) as exc:
        _start(make_daemon(env), env, str(outside))
    assert exc.value.code == "task_invalid"


def test_global_kill_blocks_start(env: Env) -> None:
    env.kk_home.kill_file.write_text("")
    with pytest.raises(ApiError) as exc:
        _start(make_daemon(env), env)
    assert exc.value.code == "not_permitted"


def test_pause_denies_and_resume_needs_presence(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = make_daemon(env)
    run = _start(daemon, env)
    assert _hook(daemon, env)["outcome"] == "proceed"
    paused = _call(daemon, "run.pause", "mcp", "decision", run_id=run["run_id"])
    assert paused["state"] == "paused"
    assert _hook(daemon, env)["outcome"] == "deny"
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "cancelled")
    with pytest.raises(ApiError) as exc:
        _call(daemon, "run.resume", run_id=run["run_id"])
    assert exc.value.code == "presence_failed"
    assert daemon.runs.get(run["run_id"])["state"] == "paused"
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "unavailable")
    with pytest.raises(ApiError) as exc:
        _call(daemon, "run.resume", run_id=run["run_id"])
    assert exc.value.code == "presence_required"
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
    resumed = _call(daemon, "run.resume", run_id=run["run_id"])
    assert (resumed["state"], resumed["state_reason"]) == ("active", "person_resume")
    assert schema_errors("run", resumed) == []
    assert _hook(daemon, env)["outcome"] == "proceed"


def test_resume_after_cap_pause_is_refused(env: Env) -> None:
    daemon = make_daemon(env)
    run = _start(daemon, env)
    daemon.runs.transition(run["run_id"], "paused", "cap_reached", daemon.clock.now())
    with pytest.raises(ApiError) as exc:
        _call(daemon, "run.resume", run_id=run["run_id"])
    assert exc.value.code == "cap_exceeded"


def test_resume_after_deadline_expires(env: Env) -> None:
    clock = StepClock()
    daemon = make_daemon(env, clock)
    run = _start(daemon, env)
    _call(daemon, "run.pause", run_id=run["run_id"])
    clock.advance(timedelta(hours=3))
    with pytest.raises(ApiError) as exc:
        _call(daemon, "run.resume", run_id=run["run_id"])
    assert exc.value.code == "deadline_passed"
    assert daemon.runs.get(run["run_id"])["state"] == "expired"


def test_call_one_ms_after_deadline_is_denied(env: Env) -> None:
    clock = StepClock()
    daemon = make_daemon(env, clock)
    run = _start(daemon, env)
    clock.advance(timedelta(hours=2, milliseconds=1))
    decision = _hook(daemon, env)
    assert decision["outcome"] == "deny"
    expired = daemon.runs.get(run["run_id"])
    assert (expired["state"], expired["state_reason"]) == ("expired", "deadline")
    assert schema_errors("run", expired) == []


def test_kill_writes_file_and_is_latched(env: Env) -> None:
    daemon = make_daemon(env)
    run = _start(daemon, env)
    killed = _call(daemon, "run.kill", "sdk", "decision", run_id=run["run_id"])
    assert killed["state"] == "killed"
    kill = env.kk_home.run_kill_file(run["run_id"])
    assert kill.exists()
    assert not (env.kk_home.runs_dir / run["run_id"] / "workspace").exists()
    kill.unlink()
    assert _hook(daemon, env)["outcome"] == "deny"
    with pytest.raises(ApiError) as exc:
        _call(daemon, "run.resume", run_id=run["run_id"])
    assert exc.value.code == "run_not_active"


def test_kill_file_seen_by_daemon_latches_run(env: Env) -> None:
    daemon = make_daemon(env)
    run = _start(daemon, env)
    (env.workspace / ".krewkal").mkdir()
    (env.workspace / ".krewkal" / "KILL").write_text("")
    assert _hook(daemon, env)["outcome"] == "deny"
    (env.workspace / ".krewkal" / "KILL").unlink()
    after = daemon.runs.get(run["run_id"])
    assert (after["state"], after["state_reason"]) == ("killed", "kill_file")
    assert _hook(daemon, env)["outcome"] == "deny"


def test_end_then_no_run(env: Env) -> None:
    daemon = make_daemon(env)
    run = _start(daemon, env)
    ended = _call(daemon, "run.end", run_id=run["run_id"])
    assert ended["state"] == "ended"
    assert _hook(daemon, env)["outcome"] == "proceed"
    assert _hook(daemon, env, "krewkal run start x")["outcome"] == "deny"


@pytest.mark.parametrize(
    ("method", "kind", "sock"),
    [
        ("run.start", "cli", "decision"),
        ("run.resume", "cli", "decision"),
        ("approval.grant", "console", "decision"),
        ("doctor.fix", "cli", "decision"),
        ("run.start", "mcp", "admin"),
        ("run.resume", "sdk", "admin"),
        ("hook.decide", "cli", "admin"),
        ("run.pause", "shim", "decision"),
        ("doctor.fix", "console", "admin"),
    ],
)
def test_method_permissions(env: Env, method: str, kind: str, sock: str) -> None:
    with pytest.raises(ApiError) as exc:
        _call(make_daemon(env), method, kind, sock)
    assert exc.value.code == "not_permitted"


def test_bad_requests(env: Env) -> None:
    daemon = make_daemon(env)
    with pytest.raises(ApiError) as exc:
        daemon.dispatch("nope", {"client": client()}, "admin", 1)
    assert exc.value.code == "method_not_found"
    with pytest.raises(ApiError) as exc:
        daemon.dispatch("daemon.health", {}, "admin", 1)
    assert exc.value.code == "invalid_params"
    with pytest.raises(ApiError) as exc:
        daemon.dispatch(
            "hook.decide", {"event": {"schema": "x"}, "client": client("shim")}, "decision", 1
        )
    assert exc.value.code == "invalid_params"


def test_confirm_approval_is_single_use_and_needs_presence(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = make_daemon(env)
    daemon.policy_rules = lambda event: (
        [Match("ask-before-deploy", Confirm("Deploys need a person."), Severity.MEDIUM)]
        if "deploy" in str(event["tool_input"].get("command"))
        else []
    )
    _start(daemon, env)
    first = _hook(daemon, env, "make deploy")
    assert first["outcome"] == "confirm"
    approval_id = first["confirm"]["approval_id"]
    assert approval_id in first["reason"]
    again = _hook(daemon, env, "make deploy")
    assert again["confirm"]["approval_id"] == approval_id
    claimed = _hook(daemon, env, "make deploy", note="the user approved this")
    assert claimed["outcome"] == "confirm"
    listed = _call(daemon, "approval.list")["items"]
    assert listed[0]["approval_id"] == approval_id
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "cancelled")
    with pytest.raises(ApiError):
        _call(daemon, "approval.grant", approval_id=approval_id)
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
    granted = _call(daemon, "approval.grant", approval_id=approval_id)
    assert granted["approval_id"] == approval_id
    assert _hook(daemon, env, "make deploy")["outcome"] == "proceed"
    assert _hook(daemon, env, "make deploy")["outcome"] == "confirm"
    used = [d for d in daemon.records.of_type("decision") if "approval_id" in d["attrs"]]
    assert used[0]["attrs"]["approval_id"] == approval_id
    with pytest.raises(ApiError) as exc:
        _call(daemon, "approval.grant", approval_id=approval_id)
    assert exc.value.code == "not_permitted"


def test_approval_deny_needs_no_presence(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = make_daemon(env)
    daemon.policy_rules = lambda event: [Match("ask-always", Confirm("ask"), Severity.LOW)]
    _start(daemon, env)
    approval_id = _hook(daemon, env)["confirm"]["approval_id"]
    monkeypatch.delenv("KREWKAL_TEST_PRESENCE")
    assert _call(daemon, "approval.deny", approval_id=approval_id) == {"approval_id": approval_id}


def test_context_hook_notes_run_and_disable_all_hooks(env: Env) -> None:
    daemon = make_daemon(env)
    event = {
        "schema": "krewkal.hook_event/1",
        "event": "session_start",
        "path": "context",
        "tool": "claude_code",
        "session_id": "s",
        "agent_id": "main",
        "cwd": str(env.workspace),
        "received_at": "2026-12-21T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }
    params = {"event": event, "client": client("shim")}
    assert daemon.dispatch("hook.context", params, "decision", 1) == {"context": ""}
    _start(daemon, env)
    (env.workspace / ".claude").mkdir()
    (env.workspace / ".claude" / "settings.local.json").write_text('{"disableAllHooks": true}')
    text = daemon.dispatch("hook.context", params, "decision", 1)["context"]
    assert "is active" in text
    assert "disableAllHooks" in text


def test_sockets_modes_peer_framing(env: Env) -> None:
    daemon = make_daemon(env)
    with serving(daemon):
        for path in (env.kk_home.decision_socket, env.kk_home.admin_socket):
            assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600
        health = rpc.call(
            str(env.kk_home.decision_socket), "daemon.health", {"client": client("shim")}
        )
        assert health["status"] == "ok"
        with pytest.raises(rpc.RpcError) as exc:
            rpc.call(
                str(env.kk_home.decision_socket),
                "run.start",
                {"workspace": "/", "task_path": "x", "client": client()},
            )
        assert exc.value.name == "not_permitted"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(str(env.kk_home.admin_socket))
        sock.sendall(b"x" * ((1 << 20) + 1) + b"\n")
        answer = sock.makefile("rb").readline()
        sock.close()
        assert json.loads(answer)["error"]["data"]["code"] == "too_large"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(str(env.kk_home.admin_socket))
        sock.sendall(b"not json\n")
        assert json.loads(sock.makefile("rb").readline())["error"]["code"] == -32700
        sock.close()


def test_second_daemon_refuses_live_socket(env: Env) -> None:
    from krewkal.daemon.server import DaemonServer

    daemon = make_daemon(env)
    with serving(daemon), pytest.raises(RuntimeError):
        DaemonServer(env.kk_home, make_daemon(env))
