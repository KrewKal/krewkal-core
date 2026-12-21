"""The run manager: start with presence, kill-file latching, deadlines, caps, resume
rules, heartbeat gaps, agent tokens and identifier checks (docs/contracts/run.md)."""

from __future__ import annotations

import inspect
from datetime import timedelta
from pathlib import Path

import pytest

from krewkal.board.run import RunState, StateReason
from krewkal.core import schemas
from krewkal.core.errors import ApiError
from krewkal.core.paths import KrewkalHome
from krewkal.core.presence_gate import PresenceGate
from krewkal.core.runs import TOKEN_TTL, Caller, Registration, RunManager
from krewkal.core.seams import DAEMON, Actor, MemoryRecordSink, PresenceResult
from krewkal.core.store import Store
from tests.core.core_helpers import CLI, ScriptedPresence, StepClock, approve_policy, write_task

PERSON = Actor(kind="person", os_user="tester")


def code(exc: pytest.ExceptionInfo[ApiError]) -> str:
    return exc.value.code


def start(manager: RunManager, ws: Path, task: str = "task.md") -> str:
    return manager.start(str(ws), task, via="cli", caller=CLI).run_id


def join(manager: RunManager, ws: Path, agent: str = "main", session: str = "s1") -> Registration:
    return manager.register(
        tool="claude_code", session_id=session, reported_agent_id=agent, cwd=str(ws)
    )


# -- start -----------------------------------------------------------------------------


def test_start_creates_a_valid_run(
    manager: RunManager,
    workspace: Path,
    presence: ScriptedPresence,
    records: MemoryRecordSink,
    home: KrewkalHome,
) -> None:
    run = manager.start(str(workspace), "task.md", via="cli", caller=CLI)
    assert run.state is RunState.ACTIVE
    assert run.started_by.presence == "os_auth"
    assert not schemas.problems("run", run.to_dict())
    assert presence.requests[0].client_kind == "cli"
    assert "Create Email Validator Function" in presence.requests[0].summary
    assert presence.requests[0].summary.isascii()
    started = records.of_type("run.started")[0]
    assert started["attrs"]["process.pid"] == 4242
    assert records.of_type("presence.checked")[0]["attrs"]["krewkal.presence.result"] == "ok"
    assert home.run_workspace_file(run.run_id).read_text().strip() == str(workspace.resolve())


def test_start_without_presence_mechanism_is_refused(
    manager: RunManager, workspace: Path, presence: ScriptedPresence, store: Store
) -> None:
    presence.result = PresenceResult.UNAVAILABLE
    with pytest.raises(ApiError) as exc:
        start(manager, workspace)
    assert code(exc) == "presence_required"
    presence.result = PresenceResult.CANCELLED
    with pytest.raises(ApiError) as exc:
        start(manager, workspace)
    assert code(exc) == "presence_failed"
    assert store.runs_in_states(list(RunState)) == []


def test_start_needs_an_applied_policy(manager: RunManager, tmp_path: Path) -> None:
    ws = tmp_path / "bare"
    ws.mkdir()
    write_task(ws)
    with pytest.raises(ApiError) as exc:
        start(manager, ws)
    assert code(exc) == "policy_unapproved"


def test_one_live_run_per_workspace_and_per_task_hash(
    manager: RunManager, workspace: Path, tmp_path: Path, store: Store
) -> None:
    start(manager, workspace)
    with pytest.raises(ApiError) as exc:
        start(manager, workspace)
    assert code(exc) == "run_exists"
    other = tmp_path / "copy"
    other.mkdir()
    write_task(other)
    approve_policy(store, other)
    with pytest.raises(ApiError) as exc:
        start(manager, other)
    assert code(exc) == "run_exists"


def test_global_and_workspace_kill_block_start(
    manager: RunManager, workspace: Path, home: KrewkalHome
) -> None:
    home.kill_file.touch()
    with pytest.raises(ApiError) as exc:
        start(manager, workspace)
    assert exc.value.data["reason"] == "global_kill"
    home.kill_file.unlink()
    (workspace / ".krewkal").mkdir()
    (workspace / ".krewkal" / "KILL").mkdir()
    with pytest.raises(ApiError) as exc:
        start(manager, workspace)
    assert exc.value.data["reason"] == "workspace_kill"


def test_task_asking_for_unpermitted_egress_fails(manager: RunManager, workspace: Path) -> None:
    write_task(workspace, "krewkal:\n  version: 1\n  egress: [evil.example.com]\n", "t2.md")
    with pytest.raises(ApiError) as exc:
        start(manager, workspace, "t2.md")
    assert code(exc) == "task_invalid"


def test_clamped_caps_and_widenings_are_in_the_prompt(
    manager: RunManager, workspace: Path, presence: ScriptedPresence, store: Store
) -> None:
    approve_policy(
        store,
        workspace,
        {
            "schema": "krewkal.policy/1",
            "policy_version": 2,
            "rules": [],
            "limits": {"caps": {"max_agents": 4}},
        },
    )
    write_task(
        workspace,
        "krewkal:\n  version: 1\n  caps:\n    max_agents: 10\n"
        "  channels: [board, claude_send_message]\n",
        "t3.md",
    )
    run = manager.start(str(workspace), "t3.md", via="cli", caller=CLI)
    assert run.caps.max_agents == 4
    summary = presence.requests[0].summary
    assert "lowered" in summary
    assert "WIDENS: channel claude_send_message" in summary


def test_start_refused_when_record_cannot_be_written(
    manager: RunManager, workspace: Path, records: MemoryRecordSink, store: Store
) -> None:
    records.fail = True
    with pytest.raises(ApiError) as exc:
        start(manager, workspace)
    assert code(exc) == "recorder_unavailable"
    assert store.runs_in_states(list(RunState)) == []


def test_presence_rate_limit(
    manager: RunManager, workspace: Path, presence: ScriptedPresence, clock: StepClock
) -> None:
    presence.result = PresenceResult.CANCELLED
    for _ in range(3):
        with pytest.raises(ApiError):
            start(manager, workspace)
    with pytest.raises(ApiError) as exc:
        start(manager, workspace)
    assert exc.value.data["reason"] == "rate_limited"
    assert len(presence.requests) == 3
    clock.advance(seconds=61)
    presence.result = PresenceResult.OK
    start(manager, workspace)


def test_presence_rate_limit_holds_across_targets(
    manager: RunManager, presence: ScriptedPresence, clock: StepClock
) -> None:
    """X7: changing the target (a new approval id each time) must not reset the limit."""
    gate = manager.presence
    presence.result = PresenceResult.CANCELLED
    refused = 0
    for n in range(20):
        try:
            gate.require(
                action="approve",
                target=f"apr_{n}",
                summary="Approve one call",
                facts={"n": n},
                client_kind="cli",
                peer_pid=None,
            )
        except ApiError as exc:
            if exc.data.get("reason") == "rate_limited":
                refused += 1
    assert len(presence.requests) == PresenceGate.MAX_TOTAL_PROMPTS
    assert refused == 20 - PresenceGate.MAX_TOTAL_PROMPTS
    clock.advance(seconds=PresenceGate.TOTAL_WINDOW_S + 1)
    presence.result = PresenceResult.OK
    gate.require(
        action="approve",
        target="apr_late",
        summary="Approve one call",
        facts={},
        client_kind="cli",
        peer_pid=None,
    )


# -- person transitions ----------------------------------------------------------------


def test_pause_resume_end(
    manager: RunManager, workspace: Path, presence: ScriptedPresence, records: MemoryRecordSink
) -> None:
    run_id = start(manager, workspace)
    paused = manager.pause(run_id, PERSON)
    assert (paused.state, paused.state_reason) == (RunState.PAUSED, StateReason.PERSON_PAUSE)
    assert manager.pause(run_id, PERSON) == paused
    resumed = manager.resume(run_id, CLI)
    assert (resumed.state, resumed.state_reason) == (RunState.ACTIVE, StateReason.PERSON_RESUME)
    assert presence.requests[-1].summary.startswith("Resume KrewKal run")
    ended = manager.end(run_id, PERSON)
    assert ended.state is RunState.ENDED
    with pytest.raises(ApiError) as exc:
        manager.end(run_id, PERSON)
    assert code(exc) == "run_not_active"
    states = [r["attrs"]["krewkal.run.state"] for r in records.of_type("run.state_changed")]
    assert states == ["paused", "active", "ended"]
    assert len(records.of_type("incident")) == 1


def test_resume_active_run_refused(manager: RunManager, workspace: Path) -> None:
    run_id = start(manager, workspace)
    with pytest.raises(ApiError) as exc:
        manager.resume(run_id, CLI)
    assert code(exc) == "run_not_active"


def test_resume_without_presence_is_refused(
    manager: RunManager, workspace: Path, presence: ScriptedPresence
) -> None:
    run_id = start(manager, workspace)
    manager.pause(run_id, PERSON)
    presence.result = PresenceResult.UNAVAILABLE
    with pytest.raises(ApiError) as exc:
        manager.resume(run_id, CLI)
    assert code(exc) == "presence_required"
    assert manager.get(run_id).state is RunState.PAUSED


def test_kill_writes_the_run_kill_file(
    manager: RunManager, workspace: Path, home: KrewkalHome
) -> None:
    run_id = start(manager, workspace)
    killed = manager.kill(run_id, PERSON)
    assert (killed.state, killed.state_reason) == (RunState.KILLED, StateReason.PERSON_KILL)
    assert home.run_kill_file(run_id).exists()
    assert manager.kill(run_id, PERSON) == killed
    with pytest.raises(ApiError):
        manager.resume(run_id, CLI)


@pytest.mark.parametrize("scope", ["global", "run", "workspace"])
def test_kill_files_are_latched(
    manager: RunManager, workspace: Path, home: KrewkalHome, scope: str
) -> None:
    run_id = start(manager, workspace)
    manager.pause(run_id, PERSON)
    path = {
        "global": home.kill_file,
        "run": home.run_kill_file(run_id),
        "workspace": workspace / ".krewkal" / "KILL",
    }[scope]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("ignored contents")
    run = manager.get(run_id)
    assert (run.state, run.state_reason) == (RunState.KILLED, StateReason.KILL_FILE)
    path.unlink()
    assert manager.get(run_id).state is RunState.KILLED


# -- deadline --------------------------------------------------------------------------


def test_call_one_ms_after_deadline_is_refused_before_timer(
    manager: RunManager, workspace: Path, clock: StepClock
) -> None:
    run_id = start(manager, workspace)
    deadline = manager.get(run_id).deadline_at
    clock.current = deadline - timedelta(milliseconds=1)
    manager.check_call(run_id, None, "tool_call")
    clock.current = deadline + timedelta(milliseconds=1)
    with pytest.raises(ApiError) as exc:
        manager.check_call(run_id, None, "tool_call")
    assert code(exc) == "deadline_passed"
    run = manager.get(run_id)
    assert (run.state, run.state_reason) == (RunState.EXPIRED, StateReason.DEADLINE)


def test_timer_tick_expires_paused_run(
    manager: RunManager, workspace: Path, clock: StepClock
) -> None:
    run_id = start(manager, workspace)
    manager.pause(run_id, PERSON)
    clock.advance(hours=2)
    runs = manager.tick()
    assert [r.state for r in runs] == [RunState.EXPIRED]
    with pytest.raises(ApiError) as exc:
        manager.resume(run_id, CLI)
    assert code(exc) == "deadline_passed"


def test_resume_does_not_move_the_deadline(
    manager: RunManager, workspace: Path, clock: StepClock
) -> None:
    run_id = start(manager, workspace)
    before = manager.get(run_id).deadline_at
    manager.pause(run_id, PERSON)
    clock.advance(minutes=30)
    assert manager.resume(run_id, CLI).deadline_at == before


def test_no_public_method_takes_deadline_or_caps() -> None:
    """run.md section 8: no API method changes deadline, caps, task or policy."""
    for name, member in inspect.getmembers(RunManager, inspect.isfunction):
        if name.startswith("_"):
            continue
        params = set(inspect.signature(member).parameters)
        assert not params & {"deadline", "caps", "deadline_at", "policy", "task"}, name


# -- caps ------------------------------------------------------------------------------

TIGHT = "krewkal:\n  version: 1\n  caps:\n    max_agents: 2\n    max_tool_calls_per_agent: 2\n"
TIGHT += "    max_tool_calls_total: 3\n"


def test_per_agent_cap_denies_and_total_cap_pauses(
    manager: RunManager, workspace: Path, records: MemoryRecordSink
) -> None:
    write_task(workspace, TIGHT, "tight.md")
    run_id = start(manager, workspace, "tight.md")
    a = join(manager, workspace, "a")
    b = join(manager, workspace, "b", "s2")
    manager.check_call(run_id, a.agent_ref, "tool_call")
    manager.check_call(run_id, a.agent_ref, "tool_call")
    with pytest.raises(ApiError) as exc:
        manager.check_call(run_id, a.agent_ref, "tool_call")
    assert exc.value.data["cap"] == "max_tool_calls_per_agent"
    assert manager.get(run_id).state is RunState.ACTIVE
    assert manager.get(run_id).counters.tool_calls == 2
    manager.check_call(run_id, b.agent_ref, "tool_call")
    with pytest.raises(ApiError) as exc:
        manager.check_call(run_id, b.agent_ref, "tool_call")
    assert exc.value.data["cap"] == "max_tool_calls_total"
    run = manager.get(run_id)
    assert (run.state, run.state_reason) == (RunState.PAUSED, StateReason.CAP_REACHED)
    assert run.counters.tool_calls == 3
    with pytest.raises(ApiError) as exc:
        manager.resume(run_id, CLI)
    assert code(exc) == "cap_exceeded"
    assert any(r["attrs"].get("krewkal.cap.name") for r in records.of_type("alert"))


def test_calls_on_a_paused_run_are_refused(manager: RunManager, workspace: Path) -> None:
    run_id = start(manager, workspace)
    manager.pause(run_id, PERSON)
    with pytest.raises(ApiError) as exc:
        manager.check_call(run_id, None, "post")
    assert code(exc) == "run_not_active"
    assert exc.value.data["state"] == "paused"


def test_system_transitions(manager: RunManager, workspace: Path) -> None:
    run_id = start(manager, workspace)
    with pytest.raises(ValueError, match="system pause"):
        manager.system_pause(run_id, StateReason.PERSON_PAUSE)
    with pytest.raises(ValueError, match="system kill"):
        manager.system_kill(run_id, StateReason.DEADLINE)
    assert manager.system_pause(run_id, StateReason.DRIFT_THRESHOLD).state is RunState.PAUSED
    assert manager.system_pause(run_id, StateReason.POLICY_RULE).state_reason is (
        StateReason.DRIFT_THRESHOLD
    )
    killed = manager.system_kill(run_id, StateReason.HIGH_SEVERITY_DETECTION)
    assert killed.state is RunState.KILLED


# -- heartbeat -------------------------------------------------------------------------


def test_heartbeat_and_gap_pause(
    manager: RunManager, workspace: Path, clock: StepClock, records: MemoryRecordSink
) -> None:
    run_id = start(manager, workspace)
    manager.tick()
    assert len(records.of_type("heartbeat")) == 1
    clock.advance(seconds=10)
    manager.tick()
    assert len(records.of_type("heartbeat")) == 1
    clock.advance(seconds=25)
    manager.tick()
    assert len(records.of_type("heartbeat")) == 2
    clock.advance(seconds=30)
    assert manager.check_heartbeat_gap() == []
    clock.advance(seconds=61)
    assert manager.check_heartbeat_gap() == [run_id]
    run = manager.get(run_id)
    assert (run.state, run.state_reason) == (RunState.PAUSED, StateReason.HEARTBEAT_GAP)
    assert records.of_type("heartbeat.gap")[0]["attrs"]["krewkal.heartbeat.gap_s"] == 91


def test_gap_uses_policy_setting(
    manager: RunManager, workspace: Path, clock: StepClock, store: Store
) -> None:
    approve_policy(
        store,
        workspace,
        {
            "schema": "krewkal.policy/1",
            "policy_version": 2,
            "rules": [],
            "heartbeat": {"max_gap_s": 300},
        },
    )
    start(manager, workspace)
    manager.tick()
    clock.advance(seconds=200)
    assert manager.check_heartbeat_gap() == []


# -- agents and tokens -----------------------------------------------------------------


def test_register_authenticate_and_revoke(
    manager: RunManager, workspace: Path, clock: StepClock
) -> None:
    run_id = start(manager, workspace)
    sub = workspace / "src"
    sub.mkdir()
    reg = manager.register(
        tool="claude_code", session_id="s1", reported_agent_id="main", cwd=str(sub)
    )
    assert reg.run_id == run_id
    assert reg.agent_token
    run, member = manager.authenticate(reg.agent_token)
    assert run.run_id == run_id
    assert member.agent_ref == reg.agent_ref
    again = join(manager, workspace)
    assert again.agent_ref == reg.agent_ref
    with pytest.raises(ApiError) as exc:
        manager.authenticate(reg.agent_token)
    assert code(exc) == "token_revoked"
    clock.advance(seconds=TOKEN_TTL.total_seconds())
    with pytest.raises(ApiError) as exc:
        manager.authenticate(again.agent_token)
    assert code(exc) == "token_revoked"
    with pytest.raises(ApiError) as exc:
        manager.authenticate("not-a-token")
    assert code(exc) == "token_invalid"


def test_tokens_revoked_when_run_ends(manager: RunManager, workspace: Path) -> None:
    run_id = start(manager, workspace)
    reg = join(manager, workspace)
    manager.kill(run_id, PERSON)
    with pytest.raises(ApiError) as exc:
        manager.authenticate(reg.agent_token)
    assert code(exc) == "token_revoked"
    assert manager.get(run_id).members[0].status == "revoked"


def test_max_agents(manager: RunManager, workspace: Path) -> None:
    write_task(workspace, TIGHT, "tight.md")
    start(manager, workspace, "tight.md")
    join(manager, workspace, "a")
    join(manager, workspace, "b")
    with pytest.raises(ApiError) as exc:
        join(manager, workspace, "c")
    assert exc.value.data["cap"] == "max_agents"


@pytest.mark.parametrize(
    "bad", ["revi\u0456ewer", "a\u200bb", "has space", "", "x" * 129, "tab\there"]
)
def test_identifiers_must_be_plain_ascii(manager: RunManager, workspace: Path, bad: str) -> None:
    start(manager, workspace)
    with pytest.raises(ApiError) as exc:
        join(manager, workspace, bad)
    assert code(exc) == "invalid_params"


def test_register_outside_any_run(manager: RunManager, tmp_path: Path) -> None:
    with pytest.raises(ApiError) as exc:
        join(manager, tmp_path)
    assert code(exc) == "run_not_found"
    with pytest.raises(ApiError):
        manager.register(tool="other", session_id="s", reported_agent_id="a", cwd="/")


def test_revoke_member(manager: RunManager, workspace: Path, records: MemoryRecordSink) -> None:
    run_id = start(manager, workspace)
    reg = join(manager, workspace)
    run = manager.revoke_member(run_id, reg.agent_ref)
    assert run.members[0].status == "revoked"
    assert records.of_type("agent.revoked")
    with pytest.raises(ApiError):
        manager.authenticate(reg.agent_token)


def test_lookup_helpers(manager: RunManager, workspace: Path) -> None:
    with pytest.raises(ApiError) as exc:
        manager.get("run_01JF0000000000000000000000")
    assert code(exc) == "run_not_found"
    with pytest.raises(ApiError):
        manager.run_for_workspace(str(workspace))
    run_id = start(manager, workspace)
    assert manager.run_for_workspace(str(workspace)).run_id == run_id
    manager.end(run_id, DAEMON)
    assert manager.run_for_workspace(str(workspace)).state is RunState.ENDED


def test_failed_safety_record_does_not_block_pause(
    home: KrewkalHome, store: Store, clock: StepClock, workspace: Path
) -> None:
    from krewkal.core.presence_gate import PresenceGate
    from krewkal.core.task_loader import DefaultTaskLoader

    sink = MemoryRecordSink()
    errors: list[str] = []
    mgr = RunManager(
        home=home,
        store=store,
        clock=clock,
        records=sink,
        presence=PresenceGate(ScriptedPresence(), sink, clock, lambda: "t"),
        task_loader=DefaultTaskLoader(),
        on_record_error=lambda kind, _exc: errors.append(kind),
    )
    run_id = mgr.start(
        str(workspace), "task.md", via="cli", caller=Caller("cli", None, "t", 501)
    ).run_id
    sink.fail = True
    assert mgr.pause(run_id, PERSON).state is RunState.PAUSED
    assert errors == ["run.state_changed", "incident"]
