"""The surfaces with the real signed recorder: the record sink feeds the watcher, a
restarted daemon picks up the records of live runs from the chain, and the summary the
daemon gives at ``run.end`` equals the one ``report --summary`` rebuilds offline."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from krewkal.cli.commands import run_cli
from krewkal.core.daemon import Daemon
from krewkal.core.paths import KrewkalHome
from krewkal.core.peercred import PeerCred
from krewkal.recorder import verify_local
from tests.core.core_helpers import MemorySecrets, ScriptedPresence, approve_policy, write_task
from tests.core.test_core_recorder_wiring import _event


def _call(daemon: Daemon, method: str, sock: str = "admin", **params: Any) -> Any:
    kind = "cli" if sock == "admin" else "shim"
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {**params, "client": {"kind": kind, "version": "t"}},
    }
    return daemon.dispatch(request, sock, PeerCred(uid=0, pid=7), "tester")  # type: ignore[arg-type]


def _daemon(home: KrewkalHome, secrets: MemorySecrets) -> Daemon:
    d = Daemon(home, presence=ScriptedPresence(), secret_backend=secrets, use_recorder=True)
    d.start()
    return d


def test_summary_survives_a_daemon_restart_and_matches_the_offline_one(tmp_path: Path) -> None:
    secrets = MemorySecrets()
    home = KrewkalHome.resolve()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    write_task(workspace)

    first = _daemon(home, secrets)
    try:
        approve_policy(first.store, workspace)
        run = _call(first, "run.start", workspace=str(workspace), task_path="task.md")
        blocked = _call(
            first, "hook.decide", "decision", event=_event(workspace, "krewkal policy apply")
        )
        assert blocked["outcome"] == "deny"
    finally:
        first.stop()

    second = _daemon(home, secrets)
    try:
        blocked = _call(
            second, "hook.decide", "decision", event=_event(workspace, "krewkal policy apply")
        )
        assert blocked["outcome"] == "deny"
        ended = _call(second, "run.end", run_id=run["run_id"])
    finally:
        second.stop()

    live = ended["summary"]
    assert live["blocked"] == 2  # one before the restart, one after
    assert verify_local(home.root).status in ("pass", "pass_with_gaps")

    out, err = io.StringIO(), io.StringIO()
    args = ["report", "--run", run["run_id"], "--summary", "--json", "--home", str(home.root)]
    assert run_cli(args, out, err) == 0, err.getvalue()
    offline = json.loads(out.getvalue())
    for key in ("blocked", "blocked_by_rule", "records", "memory", "lessons_waiting", "shadow"):
        assert offline[key] == live[key], key
    assert offline["headline"] == live["headline"]
