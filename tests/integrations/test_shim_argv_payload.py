"""The shim's payload by argv or environment, for Strands Box (box.md section 2)."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from typing import Any

import pytest

from krewkal.connectors.shim import main as shim
from krewkal.connectors.shim import render
from krewkal.core.seams import MemoryRecordSink
from tests.presence.presence_helpers import (
    Env,
    client,
    dispatch,
    make_daemon,
    serving,
    temp_env,
    write_task,
)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    with temp_env() as env:
        monkeypatch.setenv("HOME", str(env.home))
        monkeypatch.setenv("KREWKAL_HOME", str(env.kk_home.root))
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
        yield env


def _payload(env: Env, command: str) -> str:
    return json.dumps(
        {
            "session_id": "s1",
            "cwd": str(env.workspace),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        }
    )


def _run(env: Env, extra: list[str], environ: dict[str, str] | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    args = [
        "claude_code",
        "PreToolUse",
        "--home",
        str(env.kk_home.root),
        "--path",
        "policy",
        *extra,
    ]
    code = shim.run(
        args, io.BytesIO(b"stdin is ignored"), out, err, environ or {"HOME": str(env.home)}
    )
    return code, out.getvalue(), err.getvalue()


def test_argv_and_env_payloads_reach_the_daemon_with_empty_stdin(world: Env) -> None:
    daemon = make_daemon(world)
    with serving(daemon, world.workspace):
        dispatch(
            daemon,
            "run.start",
            {"workspace": str(world.workspace), "task_path": write_task(world), "client": client()},
        )
        ok = _run(world, ["--payload", _payload(world, "ls")])
        assert ok == (0, "", "")
        environ = {"HOME": str(world.home), "KK_PAYLOAD": _payload(world, "krewkal approve apr_1")}
        code, out, _ = _run(world, ["--payload-env", "KK_PAYLOAD"], environ)
        assert code == 0
        assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert isinstance(daemon.records, MemoryRecordSink)
    outcomes = [d["attrs"]["krewkal.decision.outcome"] for d in daemon.records.of_type("decision")]
    assert outcomes == ["proceed", "deny"]


def test_unset_variable_and_oversized_payload_fail_closed(world: Env) -> None:
    code, _, err = _run(world, ["--payload-env", "NOT_SET"])
    assert code == 2
    assert render.FAIL_CLOSED_REASON in err
    code, _, err = _run(world, ["--payload", "x" * (shim.MAX_STDIN + 1)])
    assert code == 2
    assert render.FAIL_CLOSED_REASON in err


@pytest.mark.parametrize(
    "extra",
    [
        ["--payload", "{}", "--payload-env", "X"],
        ["--payload-env", "lower"],
        ["--payload"],
    ],
)
def test_bad_payload_options_are_usage_errors(world: Env, extra: list[str]) -> None:
    code, _, err = _run(world, extra)
    assert code == 2
    assert "usage" in err


def test_read_payload_prefers_argv_over_stdin() -> None:
    args: dict[str, Any] = {"payload": "{}"}
    assert shim.read_payload(args, io.BytesIO(b"other"), {}) == b"{}"
    assert shim.read_payload({}, io.BytesIO(b"other"), {}) == b"other"
