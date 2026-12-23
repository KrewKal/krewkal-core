"""``max_subagent_spawns`` is counted on the agent-spawn tool's PreToolUse (run.md section 5).

The wedding gauntlet (proof/gauntlet) found the cap defined, shown and validated, but never
counted: a run capped at two spawns let a third through. Each proceeding ``subagent_spawn``
call now counts; past the cap it is denied and the run pauses, like the other total caps.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from krewkal.core.daemon import Daemon
from tests.presence.presence_helpers import (
    Env,
    client,
    dispatch,
    make_daemon,
    schema_errors,
    serving,
)

TASK = """---
krewkal:
  version: 1
  caps:
    max_subagent_spawns: 2
---
# Task: Build it

## Description
Do the work.

## Technical Requirements
Python.

## Acceptance Criteria
Tests pass.
"""


@pytest.fixture
def daemon(env: Env) -> Iterator[Daemon]:
    with serving(make_daemon(env), env.workspace) as running:
        yield running


def _spawn(
    daemon: Daemon, env: Env, tool_name: str = "subagent_spawn", session: str = "s1"
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "schema": "krewkal.hook_event/1",
        "event": "pre_tool",
        "path": "policy",
        "tool": "claude_code",
        "session_id": session,
        "agent_id": "main",
        "cwd": str(env.workspace),
        "tool_name": tool_name,
        "tool_name_raw": "Agent" if tool_name == "subagent_spawn" else "Bash",
        "tool_input": {"prompt": "help", "description": "helper"}
        if tool_name == "subagent_spawn"
        else {"command": "ls"},
        "received_at": "2026-12-23T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }
    result: dict[str, Any] = dispatch(
        daemon, "hook.decide", {"event": event, "client": client("shim")}, "decision", 9
    )
    assert schema_errors("decision", result) == []
    return result


def test_spawns_past_the_cap_are_denied_and_pause_the_run(daemon: Daemon, env: Env) -> None:
    (env.workspace / "spawn.code-task.md").write_text(TASK, encoding="utf-8")
    run = dispatch(
        daemon,
        "run.start",
        {"workspace": str(env.workspace), "task_path": "spawn.code-task.md", "client": client()},
        "admin",
        1,
    )
    run_id = run["run_id"]
    assert _spawn(daemon, env)["outcome"] == "proceed"
    assert _spawn(daemon, env, session="nested")["outcome"] == "proceed"
    assert daemon.runs.get(run_id).counters.subagent_spawns == 2
    # Other tools do not count as spawns.
    assert _spawn(daemon, env, tool_name="shell")["outcome"] == "proceed"
    assert daemon.runs.get(run_id).counters.subagent_spawns == 2
    third = _spawn(daemon, env, session="nested-2")
    assert third["outcome"] == "deny"
    assert "max_subagent_spawns" in third["reason"]
    assert daemon.runs.get(run_id).state.value == "paused"
