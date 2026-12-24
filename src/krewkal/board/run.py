"""The run object and its state machine (docs/contracts/run.md, run.schema.json).

This module is pure: no I/O, no clock. :mod:`krewkal.core.runs` loads and saves runs,
reads the clock, checks kill files and writes records; the rules live here so they can be
tested exhaustively.

Rules carried by this module:

- States are ``active``, ``paused``, ``killed``, ``expired`` and ``ended``. The last three
  are terminal: a terminal run never changes again.
- Only the transitions in :data:`TRANSITIONS` exist. Each names its trigger reason.
- The deadline and caps are fixed when the run object is created. Nothing here, or
  anywhere else, can set them on an existing run: the dataclass is frozen and the only
  constructor that takes them is :func:`new_run`.
- Counters only go up, and only for calls that pass every cap check.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from krewkal.core.ids import iso_ms, parse_ts

SCHEMA = "krewkal.run/1"


class RunState(StrEnum):
    """Run states (run.md section 2)."""

    ACTIVE = "active"
    PAUSED = "paused"
    KILLED = "killed"
    EXPIRED = "expired"
    ENDED = "ended"


TERMINAL = frozenset({RunState.KILLED, RunState.EXPIRED, RunState.ENDED})
LIVE = frozenset({RunState.ACTIVE, RunState.PAUSED})


class StateReason(StrEnum):
    """Why a run is in its current state (``state_reason``)."""

    STARTED = "started"
    PERSON_PAUSE = "person_pause"
    PERSON_RESUME = "person_resume"
    PERSON_KILL = "person_kill"
    PERSON_END = "person_end"
    KILL_FILE = "kill_file"
    DEADLINE = "deadline"
    CAP_REACHED = "cap_reached"
    DRIFT_THRESHOLD = "drift_threshold"
    HEARTBEAT_GAP = "heartbeat_gap"
    POLICY_RULE = "policy_rule"
    HIGH_SEVERITY_DETECTION = "high_severity_detection"
    IDLE = "idle"


_A, _P = RunState.ACTIVE, RunState.PAUSED
_R = StateReason

#: Every allowed (from, to, reason). Mirrors the table in run.md section 2.
TRANSITIONS: frozenset[tuple[RunState, RunState, StateReason]] = frozenset(
    {
        (_A, _P, _R.PERSON_PAUSE),
        (_A, _P, _R.CAP_REACHED),
        (_A, _P, _R.DRIFT_THRESHOLD),
        (_A, _P, _R.POLICY_RULE),
        (_A, _P, _R.HIGH_SEVERITY_DETECTION),
        (_A, _P, _R.HEARTBEAT_GAP),
        (_P, _A, _R.PERSON_RESUME),
        *((s, RunState.KILLED, _R.PERSON_KILL) for s in (_A, _P)),
        *((s, RunState.KILLED, _R.KILL_FILE) for s in (_A, _P)),
        *((s, RunState.KILLED, _R.POLICY_RULE) for s in (_A, _P)),
        *((s, RunState.KILLED, _R.HIGH_SEVERITY_DETECTION) for s in (_A, _P)),
        *((s, RunState.EXPIRED, _R.DEADLINE) for s in (_A, _P)),
        *((s, RunState.ENDED, _R.PERSON_END) for s in (_A, _P)),
        # The daemon ends an automatic run nobody has used for its idle window (ADR 0030).
        # Only an active run: a paused run waits for a person.
        (_A, RunState.ENDED, _R.IDLE),
    }
)

#: Transitions that make a run less safe. Each needs a human-presence check.
NEEDS_PRESENCE: frozenset[StateReason] = frozenset({_R.STARTED, _R.PERSON_RESUME})


class InvalidTransitionError(ValueError):
    """The requested transition is not in :data:`TRANSITIONS`."""


CAP_NAMES = (
    "max_agents",
    "max_subagent_spawns",
    "max_posts_total",
    "max_posts_per_agent",
    "max_tool_calls_total",
    "max_tool_calls_per_agent",
)


@dataclass(frozen=True)
class Caps:
    """Resolved run limits. Fixed at start."""

    max_agents: int
    max_subagent_spawns: int
    max_posts_total: int
    max_posts_per_agent: int
    max_tool_calls_total: int
    max_tool_calls_per_agent: int

    def to_dict(self) -> dict[str, int]:
        """Schema form."""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Caps:
        """Inverse of :meth:`to_dict`."""
        return cls(**{name: int(data[name]) for name in CAP_NAMES})


@dataclass(frozen=True)
class Counters:
    """Run totals. Only ever increase."""

    agents: int = 0
    subagent_spawns: int = 0
    posts: int = 0
    tool_calls: int = 0

    def to_dict(self) -> dict[str, int]:
        """Schema form."""
        return dataclasses.asdict(self)


MemberStatus = Literal["active", "revoked", "done"]


@dataclass(frozen=True)
class Member:
    """One agent membership in a run (``$defs/agent`` in run.schema.json)."""

    agent_ref: str
    run_id: str
    tool: str
    reported_agent_id: str
    session_id: str
    joined_at: datetime
    status: MemberStatus = "active"
    posts: int = 0
    tool_calls: int = 0
    tool_version: str | None = None
    model: str | None = None
    agent_type: str | None = None
    parent_agent_ref: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Schema form. Optional fields are left out when unset."""
        out: dict[str, Any] = {
            "agent_ref": self.agent_ref,
            "run_id": self.run_id,
            "tool": self.tool,
            "reported_agent_id": self.reported_agent_id,
            "session_id": self.session_id,
            "joined_at": iso_ms(self.joined_at),
            "status": self.status,
            "posts": self.posts,
            "tool_calls": self.tool_calls,
        }
        for name in ("tool_version", "model", "agent_type", "parent_agent_ref"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Member:
        """Inverse of :meth:`to_dict`."""
        return cls(
            agent_ref=data["agent_ref"],
            run_id=data["run_id"],
            tool=data["tool"],
            reported_agent_id=data["reported_agent_id"],
            session_id=data["session_id"],
            joined_at=parse_ts(data["joined_at"]),
            status=data["status"],
            posts=int(data.get("posts", 0)),
            tool_calls=int(data.get("tool_calls", 0)),
            tool_version=data.get("tool_version"),
            model=data.get("model"),
            agent_type=data.get("agent_type"),
            parent_agent_ref=data.get("parent_agent_ref"),
        )


@dataclass(frozen=True)
class TaskRef:
    """The task file a run is bound to."""

    task_id: str
    path: str
    sha256: str
    format: Literal["code_task", "sop"]
    title: str


@dataclass(frozen=True)
class StartedBy:
    """Who started the run and how presence was confirmed."""

    os_user: str
    uid: int
    presence: Literal["os_auth", "none"]
    via: Literal["cli", "console", "auto"]

    @property
    def auto(self) -> bool:
        """True for a run the daemon opened on its own (ADR 0030)."""
        return self.via == "auto"


@dataclass(frozen=True)
class Run:
    """A run object. Frozen: changes produce a new value through the functions below."""

    run_id: str
    workspace_root: str
    workspace_root_sha256: str
    task: TaskRef
    policy_sha256: str
    policy_version: int
    started_by: StartedBy
    started_at: datetime
    deadline_at: datetime
    deadline_duration: str
    caps: Caps
    counters: Counters
    state: RunState
    state_changed_at: datetime
    state_reason: StateReason
    members: tuple[Member, ...] = field(default=())

    @property
    def terminal(self) -> bool:
        """True for killed, expired and ended."""
        return self.state in TERMINAL

    def deadline_passed(self, now: datetime) -> bool:
        """True from ``deadline.at`` onward. A call at exactly the deadline is late."""
        return now >= self.deadline_at

    def member(self, agent_ref: str) -> Member | None:
        """The membership with ``agent_ref``, if any."""
        for item in self.members:
            if item.agent_ref == agent_ref:
                return item
        return None

    def to_dict(self, include_members: bool = True) -> dict[str, Any]:
        """The run object as run.schema.json defines it."""
        out: dict[str, Any] = {
            "schema": SCHEMA,
            "run_id": self.run_id,
            "workspace": {"root": self.workspace_root, "root_sha256": self.workspace_root_sha256},
            "task": {
                "task_id": self.task.task_id,
                "path": self.task.path,
                "sha256": self.task.sha256,
                "format": self.task.format,
                "title": self.task.title,
            },
            "policy": {"sha256": self.policy_sha256, "policy_version": self.policy_version},
            "started_by": dataclasses.asdict(self.started_by),
            "started_at": iso_ms(self.started_at),
            "deadline": {"at": iso_ms(self.deadline_at), "duration": self.deadline_duration},
            "caps": self.caps.to_dict(),
            "counters": self.counters.to_dict(),
            "state": self.state.value,
            "state_changed_at": iso_ms(self.state_changed_at),
            "state_reason": self.state_reason.value,
        }
        if include_members:
            out["members"] = [m.to_dict() for m in self.members]
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Run:
        """Inverse of :meth:`to_dict`."""
        task = data["task"]
        started = data["started_by"]
        return cls(
            run_id=data["run_id"],
            workspace_root=data["workspace"]["root"],
            workspace_root_sha256=data["workspace"]["root_sha256"],
            task=TaskRef(
                task_id=task["task_id"],
                path=task["path"],
                sha256=task["sha256"],
                format=task["format"],
                title=task["title"],
            ),
            policy_sha256=data["policy"]["sha256"],
            policy_version=int(data["policy"]["policy_version"]),
            started_by=StartedBy(
                os_user=started["os_user"],
                uid=int(started["uid"]),
                presence=started["presence"],
                via=started["via"],
            ),
            started_at=parse_ts(data["started_at"]),
            deadline_at=parse_ts(data["deadline"]["at"]),
            deadline_duration=data["deadline"]["duration"],
            caps=Caps.from_dict(data["caps"]),
            counters=Counters(**{k: int(v) for k, v in data["counters"].items()}),
            state=RunState(data["state"]),
            state_changed_at=parse_ts(data["state_changed_at"]),
            state_reason=StateReason(data["state_reason"]),
            members=tuple(Member.from_dict(m) for m in data.get("members", [])),
        )


def new_run(  # noqa: PLR0913 - keyword-only; every field is set once, here
    *,
    run_id: str,
    workspace_root: str,
    workspace_root_sha256: str,
    task: TaskRef,
    policy_sha256: str,
    policy_version: int,
    started_by: StartedBy,
    now: datetime,
    deadline: timedelta,
    deadline_duration: str,
    caps: Caps,
) -> Run:
    """A new active run. The only place a deadline and caps are set."""
    if deadline <= timedelta(0):
        raise ValueError("deadline must be positive")
    return Run(
        run_id=run_id,
        workspace_root=workspace_root,
        workspace_root_sha256=workspace_root_sha256,
        task=task,
        policy_sha256=policy_sha256,
        policy_version=policy_version,
        started_by=started_by,
        started_at=now,
        deadline_at=now + deadline,
        deadline_duration=deadline_duration,
        caps=caps,
        counters=Counters(),
        state=RunState.ACTIVE,
        state_changed_at=now,
        state_reason=StateReason.STARTED,
    )


def transition(run: Run, to: RunState, reason: StateReason, now: datetime) -> Run:
    """Move ``run`` to ``to`` for ``reason``. Raises :class:`InvalidTransitionError`.

    Terminal runs never move. Tokens of every member are revoked when the run becomes
    terminal (run.md section 5).
    """
    if (run.state, to, reason) not in TRANSITIONS:
        raise InvalidTransitionError(
            f"no transition from {run.state.value} to {to.value} for {reason.value}"
        )
    members = run.members
    if to in TERMINAL:
        members = tuple(
            dataclasses.replace(m, status="revoked") if m.status == "active" else m for m in members
        )
    return dataclasses.replace(
        run, state=to, state_reason=reason, state_changed_at=now, members=members
    )


CallKind = Literal["tool_call", "post", "subagent_spawn"]


@dataclass(frozen=True)
class CapCheck:
    """Outcome of a cap check for one counted call.

    ``ok`` lets the call through. Otherwise ``cap`` names the cap and ``pause_run`` says
    whether it was a total cap, which pauses the run (run.md section 3, step 6).
    """

    ok: bool
    cap: str | None = None
    pause_run: bool = False


def check_caps(run: Run, member: Member | None, kind: CallKind) -> CapCheck:
    """Check per-agent caps first (deny only), then total caps (deny and pause)."""
    caps, counters = run.caps, run.counters
    if kind == "tool_call":
        if member is not None and member.tool_calls + 1 > caps.max_tool_calls_per_agent:
            return CapCheck(ok=False, cap="max_tool_calls_per_agent")
        if counters.tool_calls + 1 > caps.max_tool_calls_total:
            return CapCheck(ok=False, cap="max_tool_calls_total", pause_run=True)
    elif kind == "post":
        if member is not None and member.posts + 1 > caps.max_posts_per_agent:
            return CapCheck(ok=False, cap="max_posts_per_agent")
        if counters.posts + 1 > caps.max_posts_total:
            return CapCheck(ok=False, cap="max_posts_total", pause_run=True)
    elif counters.subagent_spawns + 1 > caps.max_subagent_spawns:
        return CapCheck(ok=False, cap="max_subagent_spawns", pause_run=True)
    return CapCheck(ok=True)


def count_call(run: Run, member: Member | None, kind: CallKind) -> Run:
    """Increment counters for a call that passed :func:`check_caps`."""
    counters = run.counters
    members = run.members
    if kind == "tool_call":
        counters = dataclasses.replace(counters, tool_calls=counters.tool_calls + 1)
    elif kind == "post":
        counters = dataclasses.replace(counters, posts=counters.posts + 1)
    else:
        counters = dataclasses.replace(counters, subagent_spawns=counters.subagent_spawns + 1)
    if member is not None and kind != "subagent_spawn":
        field_name = "tool_calls" if kind == "tool_call" else "posts"
        members = tuple(
            dataclasses.replace(m, **{field_name: getattr(m, field_name) + 1})
            if m.agent_ref == member.agent_ref
            else m
            for m in members
        )
    return dataclasses.replace(run, counters=counters, members=members)


def can_join(run: Run) -> bool:
    """True while active memberships are below ``max_agents``.

    A membership revoked by ``agent.leave`` (its session ended) frees its place, so
    agents that run one after another do not use up the cap (ADR 0022).
    ``counters.agents`` still counts every membership ever added.
    """
    active = sum(1 for m in run.members if m.status == "active")
    return active < run.caps.max_agents


def add_member(run: Run, member: Member) -> Run:
    """Add a membership and count it. The caller checks :func:`can_join` first."""
    counters = dataclasses.replace(run.counters, agents=run.counters.agents + 1)
    return dataclasses.replace(run, members=(*run.members, member), counters=counters)


def replace_member(run: Run, member: Member) -> Run:
    """Replace the membership with the same ``agent_ref`` (status changes only)."""
    members = tuple(member if m.agent_ref == member.agent_ref else m for m in run.members)
    return dataclasses.replace(run, members=members)
