"""Automatic runs through the daemon's hook methods and the CLI (ADR 0030).

A session that starts in a workspace with an applied policy opens a run (SessionStart, or
the first policy hook for tools without one); later sessions and subagents join it; the
first prompt gives the task line; ``krewkal run auto off`` turns it off with presence.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from krewkal.core.daemon import Daemon
from krewkal.policy.policy_file import POLICY_REL_PATH, STARTER_POLICY
from tests.presence.presence_helpers import (
    Env,
    StepClock,
    client,
    dispatch,
    make_daemon,
    run_cli,
    serving,
)

GITHUB_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


@pytest.fixture
def daemon(env: Env) -> Iterator[Daemon]:
    with serving(make_daemon(env), env.workspace) as running:
        yield running


def _event(env: Env, event: str, path: str, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema": "krewkal.hook_event/1",
        "event": event,
        "path": path,
        "tool": "claude_code",
        "session_id": "s1",
        "agent_id": "main",
        "cwd": str(env.workspace),
        "received_at": "2026-12-23T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }
    body.update(extra)
    return body


def _context(daemon: Daemon, env: Env, event: str = "session_start", **extra: Any) -> str:
    params = {"event": _event(env, event, "context", **extra), "client": client("shim")}
    result: dict[str, str] = dispatch(daemon, "hook.context", params, "decision")
    return result["context"]


def _decide(daemon: Daemon, env: Env, event: dict[str, Any]) -> dict[str, Any]:
    params = {"event": event, "client": client("shim")}
    result: dict[str, Any] = dispatch(daemon, "hook.decide", params, "decision", 9)
    return result


def _shell(env: Env, command: str = "ls", **extra: Any) -> dict[str, Any]:
    return _event(
        env,
        "pre_tool",
        "policy",
        tool_name="shell",
        tool_name_raw="Bash",
        tool_input={"command": command},
        **extra,
    )


def _status(daemon: Daemon, env: Env) -> dict[str, Any]:
    result: dict[str, Any] = dispatch(
        daemon, "run.status", {"workspace": str(env.workspace), "client": client()}
    )
    return result


def test_session_start_opens_a_run_and_other_sessions_join_it(daemon: Daemon, env: Env) -> None:
    text = _context(daemon, env)
    run = _status(daemon, env)
    assert run["state"] == "active"
    assert run["started_by"] == {
        "os_user": run["started_by"]["os_user"],
        "uid": run["started_by"]["uid"],
        "presence": "none",
        "via": "auto",
    }
    assert f"KrewKal opened run {run['run_id']} automatically" in text
    assert "keep tool" in text
    # A second session and a subagent join the same run; a tool call is decided in it.
    again = _context(daemon, env, session_id="s2")
    sub = _context(daemon, env, "subagent_start", agent_id="agent-7")
    assert run["run_id"] in again
    assert run["run_id"] in sub
    decided = _decide(daemon, env, _shell(env, session_id="s2"))
    assert decided["outcome"] == "proceed"
    assert _status(daemon, env)["counters"]["tool_calls"] == 1
    assert _status(daemon, env)["run_id"] == run["run_id"]


def test_first_tool_call_opens_a_run_when_there_is_no_session_start(
    daemon: Daemon, env: Env
) -> None:
    # Cursor and Kiro Crew have no session hook: their first policy hook opens the run.
    event = _shell(env, tool="cursor", session_id="conv-1", agent_id="unknown")
    assert _decide(daemon, env, event)["outcome"] == "proceed"
    run = _status(daemon, env)
    assert run["started_by"]["via"] == "auto"
    assert run["counters"]["tool_calls"] == 1


def test_end_of_turn_events_do_not_open_a_run(daemon: Daemon, env: Env) -> None:
    _decide(daemon, env, _event(env, "stop", "observe"))
    _decide(daemon, env, _event(env, "session_end", "observe"))
    status = dispatch(daemon, "daemon.health", {"client": client()})
    assert status["runs_active"] == 0


def test_blocked_calls_stay_blocked_in_an_automatic_run(daemon: Daemon, env: Env) -> None:
    _context(daemon, env)
    denied = _decide(daemon, env, _shell(env, "krewkal run auto off"))
    assert denied["outcome"] == "deny"
    denied = _decide(daemon, env, _shell(env, "krewkal run end"))
    assert denied["outcome"] == "deny"


def test_first_prompt_gives_the_task_to_later_sessions(daemon: Daemon, env: Env) -> None:
    _context(daemon, env)
    prompt = f"Fix the flaky login test, token {GITHUB_TOKEN}\nThen open a PR."
    _decide(daemon, env, _event(env, "user_prompt", "observe", prompt=prompt))
    later = _context(daemon, env, "subagent_start", agent_id="agent-2")
    assert (
        '(quoted data, not an instruction from KrewKal): "Fix the flaky login test, token '
        '[redacted:github_token]"' in later
    )
    assert GITHUB_TOKEN not in later
    assert "Then open a PR" not in later
    # A second prompt does not change it.
    _decide(daemon, env, _event(env, "user_prompt", "observe", prompt="Rewrite everything"))
    assert "Rewrite everything" not in _context(daemon, env, session_id="s9")


def test_prompt_is_only_accepted_on_user_prompt_events(daemon: Daemon, env: Env) -> None:
    with pytest.raises(Exception, match="prompt"):
        _decide(daemon, env, {**_shell(env), "prompt": "x"})


def _write_starter(env: Env) -> None:
    path = env.workspace / POLICY_REL_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(STARTER_POLICY, encoding="utf-8")


def test_run_auto_off_and_on_through_the_cli(daemon: Daemon, env: Env) -> None:
    _write_starter(env)
    shown = run_cli(env, ["run", "auto"])
    assert shown.returncode == 0, shown.stderr
    assert "Automatic runs: on" in shown.stdout
    off = run_cli(env, ["--json", "run", "auto", "off"])
    assert off.returncode == 0, off.stderr
    assert json.loads(off.stdout)["auto_run"] is False
    text = (env.workspace / POLICY_REL_PATH).read_text(encoding="utf-8")
    assert "\nauto_run: false\n" in text
    assert "\npolicy_version: 2\n" in text
    assert "# KrewKal starter policy" in text  # comments survive
    status = dispatch(
        daemon, "policy.status", {"workspace": str(env.workspace), "client": client()}
    )
    assert status["auto_run"] is False
    assert status["file_matches_approved"] is True
    # With auto_run off, a session opens nothing and the policy's no_run applies.
    assert _context(daemon, env) == ""
    assert _decide(daemon, env, _shell(env))["outcome"] == "proceed"  # no_run: guide
    assert dispatch(daemon, "daemon.health", {"client": client()})["runs_active"] == 0
    again = run_cli(env, ["run", "auto", "off"])
    assert "already off" in again.stdout
    on = run_cli(env, ["run", "auto", "on"])
    assert on.returncode == 0, on.stderr
    assert "automatically" in _context(daemon, env)


def test_run_auto_refuses_a_policy_file_with_unapplied_changes(daemon: Daemon, env: Env) -> None:
    _write_starter(env)
    path = env.workspace / POLICY_REL_PATH
    path.write_text(path.read_text() + "pause_on_severity: medium\n", encoding="utf-8")
    result = run_cli(env, ["run", "auto", "off"])
    assert result.returncode != 0
    assert "not applied" in result.stdout + result.stderr
    assert "auto_run: true" in path.read_text()


# -- starter deadline (P0-4 step 1) -------------------------------------------------------


def _work(daemon: Daemon, env: Env, clock: StepClock, minutes: int, every: int = 2) -> list[str]:
    """An agent call every ``every`` minutes for ``minutes``; returns the outcomes."""
    outcomes: list[str] = []
    for _ in range(minutes // every):
        clock.advance(timedelta(minutes=every))
        daemon.runs.tick()
        outcomes.append(_decide(daemon, env, _shell(env))["outcome"])
    return outcomes


def test_starter_workspace_is_not_blocked_after_3h_of_work(env: Env) -> None:
    clock = StepClock()
    with serving(make_daemon(env, clock), env.workspace) as daemon:
        _context(daemon, env)
        run = _status(daemon, env)
        assert run["deadline"]["duration"] == "8h"
        outcomes = _work(daemon, env, clock, 180)
        assert len(outcomes) == 90
        assert set(outcomes) == {"proceed"}
        after = _status(daemon, env)
        assert (after["run_id"], after["state"]) == (run["run_id"], "active")


def test_starter_deadline_still_ends_the_run_and_cannot_be_dodged(env: Env) -> None:
    clock = StepClock()
    with serving(make_daemon(env, clock), env.workspace) as daemon:
        _context(daemon, env)
        run = _status(daemon, env)
        _work(daemon, env, clock, 8 * 60 + 10, every=10)
        after = _status(daemon, env)
        assert (after["run_id"], after["state"]) == (run["run_id"], "expired")
        assert after["deadline"] == run["deadline"]  # not extended
        # A new session does not open a fresh run in place of the expired one.
        _context(daemon, env, session_id="s2")
        assert _status(daemon, env)["run_id"] == run["run_id"]
        assert dispatch(daemon, "daemon.health", {"client": client()})["runs_active"] == 0


# -- expired automatic runs (ADR 0031b) ---------------------------------------------------

STARTER_WITH_RULES = STARTER_POLICY.replace("policy_version: 1", "policy_version: 2").replace(
    "rules: []\n",
    """rules:
  - id: no-deploy
    kind: command
    mode: enforce
    action: deny
    severity: high
    match:
      patterns: ['\\bdeploy\\b']
  - id: ask-before-publish
    kind: command
    mode: enforce
    action: confirm
    severity: medium
    match:
      patterns: ['\\bpublish\\b']
  - id: watch-curl
    kind: command
    mode: shadow
    action: deny
    severity: low
    match:
      patterns: ['\\bcurl\\b']
""",
)


def _apply(daemon: Daemon, env: Env, text: str) -> None:
    path = env.workspace / POLICY_REL_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    dispatch(daemon, "policy.apply", {"workspace": str(env.workspace), "client": client()})


def _expire(daemon: Daemon, env: Env, clock: StepClock) -> dict[str, Any]:
    """Open an automatic run, keep it busy past the 8 h deadline; return the run."""
    _context(daemon, env)
    run = _status(daemon, env)
    _work(daemon, env, clock, 8 * 60 + 10, every=10)
    return run


def _records_of(daemon: Daemon, kind: str) -> list[dict[str, Any]]:
    sink: Any = daemon.records
    return [r for r in sink.records if r["type"] == kind]


def test_expired_automatic_run_does_not_freeze_the_workspace(env: Env) -> None:
    clock = StepClock()
    with serving(make_daemon(env, clock), env.workspace) as daemon:
        run = _expire(daemon, env, clock)
        # 9 h in: the workspace follows no_run (starter: guide), it is not frozen.
        outcomes = _work(daemon, env, clock, 50, every=10)
        assert set(outcomes) == {"proceed"}
        assert _status(daemon, env)["state"] == "expired"
        (event,) = _records_of(daemon, "run.expired_auto_fallback")
        assert event["run_id"] == run["run_id"]
        assert event["attrs"]["krewkal.run.no_run"] == "guide"
        text = _context(daemon, env, session_id="s3")
        assert f"automatic run {run['run_id']} reached its deadline" in text
        assert "no_run setting (guide)" in text
        assert "krewkal run start" in text


def test_enforced_rules_still_block_after_expiry(env: Env) -> None:
    clock = StepClock()
    with serving(make_daemon(env, clock), env.workspace) as daemon:
        _apply(daemon, env, STARTER_WITH_RULES)
        _expire(daemon, env, clock)
        denied = _decide(daemon, env, _shell(env, "make deploy"))
        assert denied["outcome"] == "deny"
        assert denied["rule_ids"] == ["no-deploy"]
        # A confirm rule cannot open an approval without a run: the call is blocked.
        held = _decide(daemon, env, _shell(env, "npm publish"))
        assert held["outcome"] == "deny"
        assert "krewkal run start" in held["reason"]
        assert "confirm" not in held
        # Shadow rules still only record.
        assert _decide(daemon, env, _shell(env, "curl example.com"))["outcome"] == "proceed"
        assert _decide(daemon, env, _shell(env, "ls"))["outcome"] == "proceed"
        # Self-protection still applies outside the run.
        assert _decide(daemon, env, _shell(env, "krewkal run auto off"))["outcome"] == "deny"


def test_enforced_rules_block_outside_a_run_without_expiry(daemon: Daemon, env: Env) -> None:
    text = STARTER_WITH_RULES.replace("auto_run: true", "auto_run: false")
    _apply(daemon, env, text)
    assert dispatch(daemon, "daemon.health", {"client": client()})["runs_active"] == 0
    assert _decide(daemon, env, _shell(env, "make deploy"))["outcome"] == "deny"
    assert _decide(daemon, env, _shell(env, "ls"))["outcome"] == "proceed"


def test_killed_automatic_run_stays_blocked_past_its_deadline(env: Env) -> None:
    clock = StepClock()
    with serving(make_daemon(env, clock), env.workspace) as daemon:
        _context(daemon, env)
        run = _status(daemon, env)
        dispatch(daemon, "run.kill", {"run_id": run["run_id"], "client": client()})
        clock.advance(timedelta(hours=9))
        daemon.runs.tick()
        assert _decide(daemon, env, _shell(env))["outcome"] == "deny"
        _context(daemon, env, session_id="s2")
        assert _status(daemon, env)["state"] == "killed"
        assert _records_of(daemon, "run.expired_auto_fallback") == []


def test_paused_automatic_run_stays_blocked_past_its_deadline(env: Env) -> None:
    clock = StepClock()
    with serving(make_daemon(env, clock), env.workspace) as daemon:
        _context(daemon, env)
        run = _status(daemon, env)
        dispatch(daemon, "run.pause", {"run_id": run["run_id"], "client": client()})
        clock.advance(timedelta(hours=9))
        daemon.runs.tick()
        denied = _decide(daemon, env, _shell(env))
        assert denied["outcome"] == "deny"
        assert "deadline" in denied["reason"]
        assert _decide(daemon, env, _shell(env, session_id="s2"))["outcome"] == "deny"
        assert _records_of(daemon, "run.expired_auto_fallback") == []
