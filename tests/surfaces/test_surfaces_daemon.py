"""The surfaces in the real daemon over its sockets (surfaces.md sections 2 to 6).

- ``run.end`` and ``run.kill`` answer with the summary; the CLI prints it; a run the
  daemon ends itself (deadline, cap) is summarised by the timer and recorded once.
- The status line state file follows run state and counts, holds no path, and says
  ``stopped`` when the daemon stops.
- Notifications go out only when turned on, through a fake sender here.
- ``statusline install`` writes Claude Code's user settings only with presence and never
  replaces a ``statusLine`` someone else set.
"""

from __future__ import annotations

import io
import json
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from krewkal.board.run import StateReason
from krewkal.cli.commands import run_cli
from krewkal.core.daemon import Daemon
from krewkal.core.paths import KrewkalHome
from krewkal.core.seams import MemoryRecordSink, PresenceResult
from krewkal.surfaces.statusline import read_state, render, state_path
from tests.core.core_helpers import (
    MemorySecrets,
    ScriptedPresence,
    StepClock,
    approve_policy,
    write_task,
)
from tests.core.test_core_daemon import Client, err


@pytest.fixture(autouse=True)
def _claude_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


@pytest.fixture
def presence() -> ScriptedPresence:
    return ScriptedPresence()


@pytest.fixture
def clock() -> StepClock:
    return StepClock()


@pytest.fixture
def daemon(presence: ScriptedPresence, clock: StepClock) -> Iterator[Daemon]:
    d = Daemon(
        KrewkalHome.resolve(),
        presence=presence,
        records=MemoryRecordSink(),
        secret_backend=MemorySecrets(),
        clock=clock,
    )
    d.start()
    yield d
    d.stop()


@pytest.fixture
def shown(daemon: Daemon) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []

    def sender(title: str, body: str) -> bool:
        out.append((title, body))
        return True

    assert daemon.surfaces is not None
    daemon.surfaces.notifier.sender = sender
    daemon.surfaces.notifier.background = False
    return out


@pytest.fixture
def admin(daemon: Daemon) -> Iterator[Client]:
    c = Client(daemon.home.admin_socket)
    yield c
    c.close()


@pytest.fixture
def ws(tmp_path: Path, daemon: Daemon) -> Path:
    w = tmp_path / "ws"
    w.mkdir()
    write_task(w)
    approve_policy(daemon.store, w)
    return w


def _records(daemon: Daemon, kind: str) -> list[dict[str, Any]]:
    sink = daemon.records
    assert isinstance(sink, MemoryRecordSink)
    return sink.of_type(kind)


def _start(admin: Client, ws: Path) -> str:
    reply = admin.call("run.start", "cli", workspace=str(ws), task_path="task.md")
    return str(reply["result"]["run_id"])


def _tick(daemon: Daemon) -> None:
    assert daemon.surfaces is not None
    daemon.runs.tick()
    daemon.surfaces.tick()
    daemon.surfaces.write_state()


def _line(daemon: Daemon, cwd: Path) -> str:
    return render(read_state(daemon.home.root), str(cwd))


def test_run_end_answers_with_the_summary_and_records_it_once(
    daemon: Daemon, admin: Client, ws: Path
) -> None:
    run_id = _start(admin, ws)
    daemon.records.append(
        "decision",
        actor={"kind": "agent", "agent_ref": "agt_01JF8Z0A1B2C3D4E5F6G7H8J9K", "tool": "codex"},
        attrs={"krewkal.decision.outcome": "deny", "krewkal.rule.ids": ["builtin.scope"]},
        run_id=run_id,
    )
    ended = admin.call("run.end", "cli", run_id=run_id)["result"]
    summary = ended["summary"]
    assert summary["schema"] == "krewkal.run_summary/1"
    assert summary["state"] == "ended"
    assert summary["blocked"] == 1
    assert summary["agents"] == 1
    assert summary["headline"] == "This run: 1 tool call blocked."
    _tick(daemon)
    recorded = _records(daemon, "run.summarized")
    assert len(recorded) == 1
    assert recorded[0]["run_id"] == run_id
    assert recorded[0]["attrs"]["krewkal.summary.blocked"] == 1


def test_cli_prints_the_summary_after_run_end(
    daemon: Daemon, admin: Client, ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(admin, ws)
    monkeypatch.chdir(ws)
    out, errs = io.StringIO(), io.StringIO()
    code = run_cli(["run", "end", "--home", str(daemon.home.root)], out, errs)
    assert code == 0, errs.getvalue()
    text = out.getvalue()
    assert "KrewKal, run run_" in text
    assert "This run: nothing to report." in text
    assert "Shared:   nothing posted on the board" in text


def test_cli_prints_the_summary_after_run_kill(
    daemon: Daemon, admin: Client, ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(admin, ws)
    monkeypatch.chdir(ws)
    out, errs = io.StringIO(), io.StringIO()
    assert run_cli(["run", "kill", "--home", str(daemon.home.root)], out, errs) == 0
    assert "Killed run_" in out.getvalue()
    assert "stopped by you" in out.getvalue()


def test_deadline_and_cap_runs_are_summarised_by_the_daemon(
    daemon: Daemon, admin: Client, ws: Path, clock: StepClock
) -> None:
    first = _start(admin, ws)
    clock.advance(hours=48)
    _tick(daemon)
    recorded = _records(daemon, "run.summarized")
    assert [r["run_id"] for r in recorded] == [first]
    assert recorded[0]["attrs"]["krewkal.run.state"] == "expired"
    assert daemon.surfaces is not None
    assert daemon.surfaces.finish(first) is not None  # cached, not recorded again
    _tick(daemon)
    assert len(_records(daemon, "run.summarized")) == 1

    second = _start(admin, ws)
    daemon.runs.system_pause(second, StateReason.CAP_REACHED)
    _tick(daemon)
    assert [r["run_id"] for r in _records(daemon, "run.summarized")] == [first, second]


def test_statusline_state_follows_the_run_and_holds_no_path(
    daemon: Daemon, admin: Client, ws: Path, tmp_path: Path
) -> None:
    path = state_path(daemon.home.root)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert _line(daemon, ws) == "krewkal  no run here"
    run_id = _start(admin, ws)
    _tick(daemon)
    assert _line(daemon, ws / "src") == "krewkal  run active . nothing to report"
    assert _line(daemon, tmp_path / "other") == "krewkal  no run here"
    daemon.runs.system_pause(run_id, StateReason.DRIFT_THRESHOLD)
    _tick(daemon)
    assert _line(daemon, ws) == "krewkal  PAUSED: drift . krewkal run resume"
    raw = path.read_text(encoding="utf-8")
    assert str(ws) not in raw
    assert str(tmp_path) not in raw
    admin.call("run.kill", "cli", run_id=run_id)
    _tick(daemon)
    assert _line(daemon, ws) == "krewkal  STOPPED: killed . krewkal run status"


def test_statusline_says_an_expired_automatic_run_fell_back_to_no_run(
    daemon: Daemon, ws: Path, clock: StepClock
) -> None:
    # ADR 0031b: past the deadline the workspace follows no_run instead of a block.
    run = daemon.runs.auto_start(str(ws))
    assert run is not None
    _tick(daemon)
    assert _line(daemon, ws) == "krewkal  run active . nothing to report"
    clock.advance(hours=3)
    _tick(daemon)
    assert _line(daemon, ws) == "krewkal  auto run expired: no run . krewkal run start"
    state = read_state(daemon.home.root)
    assert state is not None
    (entry,) = state["runs"]
    assert entry["auto_fallback"] is True


def test_state_file_says_stopped_after_the_daemon_stops(
    presence: ScriptedPresence, clock: StepClock
) -> None:
    d = Daemon(
        KrewkalHome.resolve(),
        presence=presence,
        records=MemoryRecordSink(),
        secret_backend=MemorySecrets(),
        clock=clock,
    )
    d.start()
    state = read_state(d.home.root)
    assert state is not None
    assert (state["daemon"], state["pid"]) == ("running", os.getpid())
    d.stop()
    state = read_state(d.home.root)
    assert state is not None
    assert state["daemon"] == "stopped"


def test_notifications_only_when_turned_on_with_presence(
    daemon: Daemon,
    admin: Client,
    ws: Path,
    presence: ScriptedPresence,
    shown: list[tuple[str, str]],
) -> None:
    run_id = _start(admin, ws)
    daemon.runs.system_pause(run_id, StateReason.DRIFT_THRESHOLD)
    _tick(daemon)
    assert shown == []  # off by default

    presence.result = PresenceResult.FAILED
    assert err(admin.call("surfaces.configure", "cli", notify=True)) == "presence_failed"
    assert not daemon.home.config.exists()
    presence.result = PresenceResult.OK
    reply = admin.call("surfaces.configure", "cli", notify=True, quiet_hours="22:00-07:00")[
        "result"
    ]
    assert reply["notify"] is True
    assert reply["quiet_hours"] == "22:00-07:00"
    assert presence.requests[-1].action == "surfaces_change"
    assert stat.S_IMODE(daemon.home.config.stat().st_mode) == 0o600
    status = admin.call("surfaces.status", "cli")["result"]
    assert status["notify"] is True
    assert status["run_summary"] is True

    admin.call("run.resume", "cli", run_id=run_id)
    daemon.runs.system_pause(run_id, StateReason.DRIFT_THRESHOLD)
    _tick(daemon)
    assert len(shown) == 1
    title, body = shown[0]
    assert title == "KrewKal: run paused (drift)"
    assert "krewkal run resume" in body
    assert str(ws) not in title + body

    test = admin.call("surfaces.notify_test", "cli")["result"]
    assert test["shown"] is True
    assert len(shown) == 2


def test_configure_refuses_bad_values_and_a_hand_edited_config(
    daemon: Daemon, admin: Client
) -> None:
    assert err(admin.call("surfaces.configure", "cli", notify="yes")) == "invalid_params"
    assert err(admin.call("surfaces.configure", "cli", quiet_hours="late")) == "invalid_params"
    assert err(admin.call("surfaces.configure", "cli")) == "invalid_params"
    daemon.home.config.write_text('schema = "krewkal.config/1"\n', encoding="utf-8")
    os.chmod(daemon.home.config, 0o600)
    daemon._load_config()
    assert err(admin.call("surfaces.configure", "cli", notify=True)) == "invalid_params"


def _settings(tmp_path: Path) -> Path:
    return Path.home() / ".claude" / "settings.json"


def test_statusline_install_needs_presence_and_never_overwrites(
    daemon: Daemon, admin: Client, presence: ScriptedPresence, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    dry = admin.call("surfaces.statusline", "cli", action="install", dry_run=True)["result"]
    assert dry["status"] == "would_install"
    assert '"statusLine"' in dry["snippet"]
    assert not settings.exists()
    assert presence.requests == []

    presence.result = PresenceResult.FAILED
    reply = admin.call("surfaces.statusline", "cli", action="install")
    assert err(reply) == "presence_failed"
    assert not settings.exists()

    presence.result = PresenceResult.OK
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"model": "opus", "hooks": {}}), encoding="utf-8")
    done = admin.call("surfaces.statusline", "cli", action="install")["result"]
    assert (done["status"], done["changed"]) == ("installed", True)
    written = json.loads(settings.read_text(encoding="utf-8"))
    assert written["model"] == "opus"
    assert written["statusLine"]["type"] == "command"
    assert " -m krewkal statusline --home " in written["statusLine"]["command"]
    again = admin.call("surfaces.statusline", "cli", action="install")["result"]
    assert (again["status"], again["changed"]) == ("installed", False)
    assert admin.call("surfaces.status", "cli")["result"]["statusline"] == "installed"

    removed = admin.call("surfaces.statusline", "cli", action="remove")["result"]
    assert removed["changed"] is True
    assert "statusLine" not in json.loads(settings.read_text(encoding="utf-8"))

    theirs = {"statusLine": {"type": "command", "command": "~/.claude/mine.sh"}, "model": "x"}
    settings.write_text(json.dumps(theirs), encoding="utf-8")
    before = settings.read_text(encoding="utf-8")
    asked = len(presence.requests)
    kept = admin.call("surfaces.statusline", "cli", action="install")["result"]
    assert kept["status"] == "other_statusline"
    assert kept["changed"] is False
    assert settings.read_text(encoding="utf-8") == before
    assert len(presence.requests) == asked
    not_ours = admin.call("surfaces.statusline", "cli", action="remove")["result"]
    assert not_ours["status"] == "other_statusline"
    assert settings.read_text(encoding="utf-8") == before


def test_statusline_cli_print_and_refusal(daemon: Daemon, admin: Client, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    home = ["--home", str(daemon.home.root)]
    out, errs = io.StringIO(), io.StringIO()
    assert run_cli(["statusline", "install", "--print", *home], out, errs) == 0
    assert "statusLine" in out.getvalue()
    assert not settings.exists()
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"statusLine": {"type": "command", "command": "x"}}))
    out = io.StringIO()
    assert run_cli(["statusline", "install", *home], out, errs) == 1
    assert "leaves it alone" in out.getvalue()


def test_methods_are_cli_only(daemon: Daemon) -> None:
    agent = Client(daemon.home.decision_socket)
    try:
        for method in ("surfaces.configure", "surfaces.statusline", "surfaces.notify_test"):
            assert err(agent.call(method, "mcp")) == "not_permitted"
    finally:
        agent.close()
