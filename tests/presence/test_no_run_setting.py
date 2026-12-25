"""The workspace policy's ``no_run`` decides policy hooks when no run is active.

The wedding gauntlet (proof/gauntlet) found ``no_run`` validated but never read: the daemon
always used ``guide``. An agent that ended an active run (which needs no presence,
ADR 0020) then carried on with no run rules at all, even under ``no_run: deny``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from krewkal.core.daemon import Daemon
from krewkal.policy.policy_file import POLICY_REL_PATH
from tests.presence.presence_helpers import (
    Env,
    StepClock,
    client,
    dispatch,
    make_daemon,
    serving,
    write_task,
)

DENY_POLICY = """\
schema: krewkal.policy/1
policy_version: 2
no_run: deny
rules: []
"""


@pytest.fixture
def daemon(env: Env) -> Iterator[Daemon]:
    with serving(make_daemon(env), env.workspace) as running:
        yield running


def _hook(daemon: Daemon, env: Env, cwd: str | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {
        "schema": "krewkal.hook_event/1",
        "event": "pre_tool",
        "path": "policy",
        "tool": "claude_code",
        "session_id": "s1",
        "agent_id": "main",
        "cwd": cwd or str(env.workspace),
        "tool_name": "shell",
        "tool_name_raw": "Bash",
        "tool_input": {"command": "ls"},
        "received_at": "2026-12-23T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }
    result: dict[str, Any] = dispatch(
        daemon, "hook.decide", {"event": event, "client": client("shim")}, "decision", 9
    )
    return result


def _admin(daemon: Daemon, method: str, **params: Any) -> Any:
    return dispatch(daemon, method, {**params, "client": client()}, "admin", 1)


def test_starter_policy_keeps_guide(daemon: Daemon, env: Env) -> None:
    assert _hook(daemon, env)["outcome"] == "proceed"


def test_no_run_deny_holds_after_the_run_ends(daemon: Daemon, env: Env) -> None:
    path = env.workspace / POLICY_REL_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DENY_POLICY, encoding="utf-8")
    _admin(daemon, "policy.apply", workspace=str(env.workspace))
    assert _hook(daemon, env)["outcome"] == "deny"
    sub = env.workspace / "src" / "pkg"
    sub.mkdir(parents=True)
    assert _hook(daemon, env, cwd=str(sub))["outcome"] == "deny"
    run = _admin(daemon, "run.start", workspace=str(env.workspace), task_path=write_task(env))
    assert _hook(daemon, env)["outcome"] == "proceed"
    _admin(daemon, "run.end", run_id=run["run_id"])
    denied = _hook(daemon, env)
    assert denied["outcome"] == "deny"
    assert "No KrewKal run is active" in denied["reason"]
    # Outside any workspace with a policy, the daemon default (guide) still applies.
    elsewhere = env.base / "elsewhere"
    elsewhere.mkdir()
    assert _hook(daemon, env, cwd=str(elsewhere))["outcome"] == "proceed"


def test_hardened_workspace_still_blocks_after_expiry(env: Env) -> None:
    # ADR 0031b changes only automatic runs: under no_run: deny a run that reaches its
    # deadline still leaves every call blocked.
    clock = StepClock()
    with serving(make_daemon(env, clock), env.workspace) as daemon:
        path = env.workspace / POLICY_REL_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DENY_POLICY, encoding="utf-8")
        _admin(daemon, "policy.apply", workspace=str(env.workspace))
        run = _admin(daemon, "run.start", workspace=str(env.workspace), task_path=write_task(env))
        assert _hook(daemon, env)["outcome"] == "proceed"
        clock.advance(timedelta(hours=3))
        daemon.runs.tick()
        assert _hook(daemon, env)["outcome"] == "deny"
        assert daemon.runs.get(run["run_id"]).state.value == "expired"
        assert daemon.runs.fallback_at(str(env.workspace)) is None
        assert _hook(daemon, env)["outcome"] == "deny"
