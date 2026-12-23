"""The pure run state machine: every allowed transition, every refused one, caps and
counters (docs/contracts/run.md sections 2, 3 and 5)."""

from __future__ import annotations

import dataclasses
import itertools
from datetime import timedelta

import pytest

from krewkal.board.run import (
    LIVE,
    NEEDS_PRESENCE,
    TERMINAL,
    TRANSITIONS,
    Caps,
    InvalidTransitionError,
    Member,
    Run,
    RunState,
    StartedBy,
    StateReason,
    TaskRef,
    add_member,
    can_join,
    check_caps,
    count_call,
    new_run,
    transition,
)
from krewkal.core import schemas
from tests.core.core_helpers import T0

S = RunState
R = StateReason

#: run.md section 2, written out by hand so a change to TRANSITIONS shows up here.
CONTRACT_TABLE = {
    (S.ACTIVE, S.PAUSED, R.PERSON_PAUSE),
    (S.ACTIVE, S.PAUSED, R.CAP_REACHED),
    (S.ACTIVE, S.PAUSED, R.DRIFT_THRESHOLD),
    (S.ACTIVE, S.PAUSED, R.POLICY_RULE),
    (S.ACTIVE, S.PAUSED, R.HIGH_SEVERITY_DETECTION),
    (S.ACTIVE, S.PAUSED, R.HEARTBEAT_GAP),
    (S.PAUSED, S.ACTIVE, R.PERSON_RESUME),
    (S.ACTIVE, S.KILLED, R.PERSON_KILL),
    (S.PAUSED, S.KILLED, R.PERSON_KILL),
    (S.ACTIVE, S.KILLED, R.KILL_FILE),
    (S.PAUSED, S.KILLED, R.KILL_FILE),
    (S.ACTIVE, S.KILLED, R.POLICY_RULE),
    (S.PAUSED, S.KILLED, R.POLICY_RULE),
    (S.ACTIVE, S.KILLED, R.HIGH_SEVERITY_DETECTION),
    (S.PAUSED, S.KILLED, R.HIGH_SEVERITY_DETECTION),
    (S.ACTIVE, S.EXPIRED, R.DEADLINE),
    (S.PAUSED, S.EXPIRED, R.DEADLINE),
    (S.ACTIVE, S.ENDED, R.PERSON_END),
    (S.PAUSED, S.ENDED, R.PERSON_END),
    (S.ACTIVE, S.ENDED, R.IDLE),  # automatic runs only (ADR 0030)
}

CAPS = Caps(
    max_agents=2,
    max_subagent_spawns=1,
    max_posts_total=3,
    max_posts_per_agent=2,
    max_tool_calls_total=3,
    max_tool_calls_per_agent=2,
)


def make_run(caps: Caps = CAPS) -> Run:
    return new_run(
        run_id="run_01JF0000000000000000000000",
        workspace_root="/work/repo",
        workspace_root_sha256="sha256:" + "1" * 64,
        task=TaskRef(
            task_id="task_0123456789ab",
            path="task.md",
            sha256="sha256:" + "2" * 64,
            format="code_task",
            title="Example",
        ),
        policy_sha256="sha256:" + "3" * 64,
        policy_version=1,
        started_by=StartedBy(os_user="tester", uid=501, presence="os_auth", via="cli"),
        now=T0,
        deadline=timedelta(hours=2),
        deadline_duration="2h",
        caps=caps,
    )


def in_state(run: Run, state: RunState) -> Run:
    """Bring ``run`` to ``state`` through allowed transitions only."""
    if state is S.ACTIVE:
        return run
    if state is S.PAUSED:
        return transition(run, S.PAUSED, R.PERSON_PAUSE, T0)
    reason = {S.KILLED: R.PERSON_KILL, S.EXPIRED: R.DEADLINE, S.ENDED: R.PERSON_END}[state]
    return transition(run, state, reason, T0)


def member(ref: str = "agt_01JF0000000000000000000001") -> Member:
    return Member(
        agent_ref=ref,
        run_id="run_01JF0000000000000000000000",
        tool="claude_code",
        reported_agent_id="main",
        session_id="s1",
        joined_at=T0,
    )


def test_transition_table_matches_contract() -> None:
    assert TRANSITIONS == CONTRACT_TABLE


def test_presence_needed_only_for_less_safe_moves() -> None:
    assert {R.STARTED, R.PERSON_RESUME} == NEEDS_PRESENCE


@pytest.mark.parametrize(("frm", "to", "reason"), sorted(CONTRACT_TABLE))
def test_each_allowed_transition(frm: RunState, to: RunState, reason: StateReason) -> None:
    run = in_state(make_run(), frm)
    later = T0 + timedelta(minutes=5)
    moved = transition(run, to, reason, later)
    assert (moved.state, moved.state_reason, moved.state_changed_at) == (to, reason, later)
    assert moved.deadline_at == run.deadline_at
    assert moved.caps == run.caps
    assert not schemas.problems("run", moved.to_dict())


ALL = list(itertools.product(list(S), list(S), list(R)))


@pytest.mark.parametrize(
    ("frm", "to", "reason"), [t for t in ALL if t not in CONTRACT_TABLE and t[0] in LIVE]
)
def test_every_other_transition_from_a_live_state_is_refused(
    frm: RunState, to: RunState, reason: StateReason
) -> None:
    run = in_state(make_run(), frm)
    with pytest.raises(InvalidTransitionError):
        transition(run, to, reason, T0)


@pytest.mark.parametrize("terminal", sorted(TERMINAL))
@pytest.mark.parametrize(("to", "reason"), list(itertools.product(list(S), list(R))))
def test_terminal_runs_never_move(terminal: RunState, to: RunState, reason: StateReason) -> None:
    run = in_state(make_run(), terminal)
    with pytest.raises(InvalidTransitionError):
        transition(run, to, reason, T0)


def test_new_run_is_active_and_valid() -> None:
    run = make_run()
    assert run.state is S.ACTIVE
    assert run.state_reason is R.STARTED
    assert run.deadline_at == T0 + timedelta(hours=2)
    assert not schemas.problems("run", run.to_dict())
    assert Run.from_dict(run.to_dict()) == run


def test_new_run_refuses_non_positive_deadline() -> None:
    base = make_run()
    with pytest.raises(ValueError, match="positive"):
        new_run(
            run_id="run_01JF0000000000000000000000",
            workspace_root="/w",
            workspace_root_sha256="sha256:" + "1" * 64,
            task=base.task,
            policy_sha256="sha256:" + "3" * 64,
            policy_version=1,
            started_by=base.started_by,
            now=T0,
            deadline=timedelta(0),
            deadline_duration="1m",
            caps=CAPS,
        )


def test_run_is_frozen() -> None:
    run = make_run()
    with pytest.raises(dataclasses.FrozenInstanceError):
        run.deadline_at = T0 + timedelta(days=1)  # type: ignore[misc]


def test_deadline_boundary() -> None:
    run = make_run()
    assert not run.deadline_passed(run.deadline_at - timedelta(milliseconds=1))
    assert run.deadline_passed(run.deadline_at)
    assert run.deadline_passed(run.deadline_at + timedelta(milliseconds=1))


def test_terminal_transition_revokes_members() -> None:
    run = add_member(make_run(), member())
    killed = transition(run, S.KILLED, R.PERSON_KILL, T0)
    assert [m.status for m in killed.members] == ["revoked"]
    paused = transition(run, S.PAUSED, R.PERSON_PAUSE, T0)
    assert [m.status for m in paused.members] == ["active"]


def test_per_agent_cap_denies_without_pausing() -> None:
    m = member()
    run = add_member(make_run(), m)
    for _ in range(2):
        assert check_caps(run, run.member(m.agent_ref), "tool_call").ok
        run = count_call(run, run.member(m.agent_ref), "tool_call")
    verdict = check_caps(run, run.member(m.agent_ref), "tool_call")
    assert (verdict.ok, verdict.cap, verdict.pause_run) == (
        False,
        "max_tool_calls_per_agent",
        False,
    )


def test_total_cap_denies_and_pauses() -> None:
    a, b = member(), member("agt_01JF0000000000000000000002")
    run = add_member(add_member(make_run(), a), b)
    run = count_call(run, run.member(a.agent_ref), "post")
    run = count_call(run, run.member(a.agent_ref), "post")
    run = count_call(run, run.member(b.agent_ref), "post")
    verdict = check_caps(run, run.member(b.agent_ref), "post")
    assert (verdict.ok, verdict.cap, verdict.pause_run) == (False, "max_posts_total", True)


def test_subagent_spawn_cap() -> None:
    run = make_run()
    assert check_caps(run, None, "subagent_spawn").ok
    run = count_call(run, None, "subagent_spawn")
    verdict = check_caps(run, None, "subagent_spawn")
    assert verdict.cap == "max_subagent_spawns"
    assert verdict.pause_run


def test_counters_only_go_up_and_track_members() -> None:
    m = member()
    run = add_member(make_run(), m)
    run = count_call(run, run.member(m.agent_ref), "tool_call")
    run = count_call(run, run.member(m.agent_ref), "post")
    assert run.counters.tool_calls == 1
    assert run.counters.posts == 1
    assert run.counters.agents == 1
    got = run.member(m.agent_ref)
    assert got is not None
    assert (got.tool_calls, got.posts) == (1, 1)


def test_max_agents() -> None:
    run = make_run()
    run = add_member(run, member())
    assert can_join(run)
    run = add_member(run, member("agt_01JF0000000000000000000002"))
    assert not can_join(run)
