"""Day-1 surfaces for automatic runs (ADR 0030): the end-of-run summary, the period
report and the status line, through the real daemon and the real signed recorder."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from krewkal.cli.commands import run_cli
from krewkal.core.daemon import Daemon
from krewkal.core.paths import KrewkalHome
from krewkal.core.peercred import PeerCred
from krewkal.roi.chain import load_chain
from krewkal.roi.report import build_report
from krewkal.surfaces import statusline
from krewkal.surfaces.summary import render_summary, summary_doc, tally_from_records
from tests.core.core_helpers import MemorySecrets, ScriptedPresence, StepClock, approve_policy


def _call(daemon: Daemon, method: str, sock: str = "admin", **params: Any) -> Any:
    kind = "cli" if sock == "admin" else "shim"
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {**params, "client": {"kind": kind, "version": "t"}},
    }
    return daemon.dispatch(request, sock, PeerCred(uid=0, pid=7), "tester")  # type: ignore[arg-type]


def _event(workspace: Path, event: str, path: str, **extra: Any) -> dict[str, Any]:
    return {
        "schema": "krewkal.hook_event/1",
        "event": event,
        "path": path,
        "tool": "claude_code",
        "session_id": "s1",
        "agent_id": "main",
        "cwd": str(workspace),
        "received_at": "2026-12-23T10:00:00.000Z",
        "raw_sha256": "sha256:" + "1" * 64,
        "truncated": False,
        **extra,
    }


def test_idle_automatic_run_is_summarised_reported_and_shown(tmp_path: Path) -> None:
    home = KrewkalHome.resolve()
    clock = StepClock(datetime.now(UTC))
    daemon = Daemon(
        home,
        presence=ScriptedPresence(),
        secret_backend=MemorySecrets(),
        use_recorder=True,
        clock=clock,
    )
    daemon.start()
    workspace = (tmp_path / "ws").resolve()
    workspace.mkdir()
    try:
        approve_policy(daemon.store, workspace)
        _call(
            daemon, "hook.context", "decision", event=_event(workspace, "session_start", "context")
        )
        _call(
            daemon,
            "hook.decide",
            "decision",
            event=_event(workspace, "user_prompt", "observe", prompt="Add a CSV export"),
        )
        shell = _event(
            workspace,
            "pre_tool",
            "policy",
            tool_name="shell",
            tool_name_raw="Bash",
            tool_input={"command": "ls"},
        )
        assert _call(daemon, "hook.decide", "decision", event=shell)["outcome"] == "proceed"
        run = _call(daemon, "run.status", workspace=str(workspace))
        assert run["started_by"]["via"] == "auto"
        assert daemon.surfaces is not None
        daemon.surfaces.tick()
        state = daemon.surfaces.state_doc()
        entry = statusline.find_run(state, str(workspace))
        assert entry is not None
        assert entry["state"] == "active"
        assert statusline.render(state, str(workspace), alive=lambda _pid: True).startswith(
            "krewkal  "
        )

        clock.advance(minutes=31)
        daemon.runs.tick()
        daemon.surfaces.tick()
        ended = _call(daemon, "run.status", run_id=run["run_id"])
        assert (ended["state"], ended["state_reason"]) == ("ended", "idle")
        state = daemon.surfaces.state_doc()
        line = statusline.render(state, str(workspace), alive=lambda _pid: True)
        assert "run ended" in line
    finally:
        daemon.stop()

    records = load_chain(home.root).records
    kinds = [r["type"] for r in records if r.get("run_id") == run["run_id"]]
    for expected in ("run.started", "run.task_set", "decision", "run.state_changed"):
        assert expected in kinds
    assert "run.summarized" in kinds
    assert "run.acceptance_checked" in kinds  # the daemon ran the end-of-run check
    assert "Add a CSV export" not in json.dumps(records)

    tally, resolved = tally_from_records(records, run["run_id"])
    text = render_summary(summary_doc(tally, resolved))
    assert "ended when its agents went idle" in text

    now = datetime.now(UTC)
    report = build_report(home.root, since=now - timedelta(days=1), now=now + timedelta(hours=1))
    assert run["run_id"] in [r["run_id"] for r in report["runs"]]

    out, err = io.StringIO(), io.StringIO()
    code = run_cli(["report", "--home", str(home.root), "--since", "1d", "--json"], out, err)
    assert code == 0, err.getvalue()
    assert run["run_id"] in [r["run_id"] for r in json.loads(out.getvalue())["runs"]]
