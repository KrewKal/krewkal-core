"""Run lifecycle in the daemon (docs/contracts/run.md).

:mod:`krewkal.board.run` holds the pure state machine; this module adds what needs the
outside world: the store, the clock, kill-switch files, the presence gate, the task
loader and records.

Every public method first brings the run up to date (:meth:`RunManager.refresh`): a kill
file seen anywhere moves the run to ``killed`` and the run stays there (kills are
latched); a passed deadline moves it to ``expired``. So a call that arrives 1 ms after the
deadline is refused even if the daemon's timer has not fired yet.

Presence checks can take up to 120 s, so they run without the store lock. Start and
resume therefore check, prompt, and then check again before committing.

Making a run safer (pause, kill, end) never needs presence. Making it less safe (start,
resume) always does. No method here, or anywhere, takes a new deadline or new caps for
an existing run.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from krewkal.board.run import (
    LIVE,
    TERMINAL,
    CallKind,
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
    replace_member,
    transition,
)
from krewkal.board.run_limits import LimitsError, ResolvedLimits, resolve_limits
from krewkal.core.clock import Clock
from krewkal.core.errors import ApiError
from krewkal.core.ids import b64url, iso_ms, new_id, parse_duration, parse_ts, task_id_for
from krewkal.core.paths import KrewkalHome, atomic_write, kill_file_present, workspace_kill_file
from krewkal.core.presence_gate import PresenceGate
from krewkal.core.seams import DAEMON, Actor, RecordSink, TaskLoader
from krewkal.core.store import Store

TOKEN_TTL = timedelta(hours=24)
HEARTBEAT_INTERVAL = timedelta(seconds=30)
DEFAULT_MAX_GAP_S = 60
META_LAST_HEARTBEAT = "last_heartbeat_at"

TOOLS = frozenset(
    {"claude_code", "codex", "cursor", "kiro_cli", "kiro_crew", "strands", "sdk", "unknown"}
)
#: Threat model X9: identifiers are printable ASCII with no spaces. This also rules out
#: Unicode category Cf and look-alike letters from other scripts.
_IDENT = re.compile(r"^[\x21-\x7e]{1,128}$")

#: Reasons that pause a run without a person.
SYSTEM_PAUSE_REASONS = frozenset(
    {
        StateReason.CAP_REACHED,
        StateReason.DRIFT_THRESHOLD,
        StateReason.POLICY_RULE,
        StateReason.HIGH_SEVERITY_DETECTION,
        StateReason.HEARTBEAT_GAP,
    }
)
#: Reasons that kill a run without a person.
SYSTEM_KILL_REASONS = frozenset({StateReason.POLICY_RULE, StateReason.HIGH_SEVERITY_DETECTION})
#: Transitions that also write an incident record (run.md section 2).
INCIDENT_STATES = frozenset({RunState.PAUSED, RunState.KILLED})

Via = Literal["cli", "console"]


@dataclass(frozen=True)
class Caller:
    """Who is asking, as the daemon saw the connection."""

    client_kind: str
    peer_pid: int | None
    os_user: str
    uid: int


@dataclass(frozen=True)
class Registration:
    """Result of ``agent.register``. ``agent_token`` is shown once and never stored."""

    agent_ref: str
    agent_token: str
    run_id: str
    task_id: str


def token_hash(token: str) -> str:
    """How a token is stored: ``sha256:`` and the hex digest."""
    return "sha256:" + hashlib.sha256(token.encode("ascii")).hexdigest()


def _check_ident(name: str, value: str | None, *, required: bool = True) -> None:
    if value is None:
        if required:
            raise ApiError("invalid_params", f"{name} is required", field=name)
        return
    if not _IDENT.match(value):
        raise ApiError(
            "invalid_params",
            f"{name} must be 1 to 128 printable ASCII characters without spaces",
            field=name,
        )


def _is_within(path: str, root: str) -> bool:
    p = os.path.normpath(path)
    r = os.path.normpath(root)
    if r == os.sep:
        return p.startswith(os.sep)
    return p == r or p.startswith(r + os.sep)


SESSION_META_PREFIX = "hook_session:"


def _session_key(tool: str, session_id: str | None) -> str | None:
    """Store key of a hook session's run binding; None for an unnamed session."""
    if not session_id or session_id == "unknown":
        return None
    digest = hashlib.sha256(f"{tool}\x00{session_id}".encode()).hexdigest()
    return SESSION_META_PREFIX + digest


def root_sha256(root: str) -> str:
    """SHA-256 of the workspace root path bytes (run.schema.json ``root_sha256``)."""
    return "sha256:" + hashlib.sha256(os.fsencode(root)).hexdigest()


def start_summary(task_title: str, task_sha256: str, limits: ResolvedLimits) -> str:
    """The daemon-written text of the ``run start`` presence prompt (task-file.md 2.1)."""
    caps = ", ".join(f"{k}={v}" for k, v in limits.caps.to_dict().items())
    parts = [
        f"Start a KrewKal run: {task_title}",
        f"task {task_sha256[7:19]}",
        f"deadline {limits.deadline}",
        f"scope {', '.join(limits.scope_write)}",
        *([f"scratch {', '.join(limits.scope_scratch)}"] if limits.scope_scratch else []),
        f"egress {', '.join(limits.egress) or 'none'}",
        f"freeze {'on' if limits.freeze else 'off'}",
        f"caps {caps}",
    ]
    parts += [f"note: {n}" for n in limits.notes]
    parts += [f"WIDENS: {w}" for w in limits.widenings]
    return "; ".join(parts)


class RunManager:
    """Starts, checks and moves runs. Shared by every daemon thread."""

    def __init__(  # noqa: PLR0913 - the daemon wires these once
        self,
        *,
        home: KrewkalHome,
        store: Store,
        clock: Clock,
        records: RecordSink,
        presence: PresenceGate,
        task_loader: TaskLoader,
        on_record_error: Callable[[str, Exception], None] | None = None,
    ) -> None:
        self.home = home
        self.store = store
        self.clock = clock
        self.records = records
        self.presence = presence
        self.task_loader = task_loader
        self._on_record_error = on_record_error
        self._last_heartbeat: datetime | None = None

    # -- records -----------------------------------------------------------------------

    def _record(
        self,
        record_type: str,
        *,
        run_id: str | None,
        attrs: Mapping[str, Any],
        actor: Actor = DAEMON,
        required: bool,
    ) -> None:
        """Append a record. ``required`` records refuse the action when they fail;
        others (records of a safer state) are reported and the action stands."""
        try:
            self.records.append(record_type, actor=actor.to_dict(), attrs=attrs, run_id=run_id)
        except Exception as exc:
            if required:
                raise ApiError("recorder_unavailable", "the record could not be written") from exc
            if self._on_record_error is not None:
                self._on_record_error(record_type, exc)

    def _record_transition(self, before: Run, after: Run, actor: Actor) -> None:
        attrs = {
            "krewkal.run.state": after.state.value,
            "krewkal.run.state_reason": after.state_reason.value,
        }
        self._record(
            "run.state_changed", run_id=after.run_id, attrs=attrs, actor=actor, required=False
        )
        if (
            after.state in INCIDENT_STATES and before.state != after.state
        ) or after.state_reason is StateReason.HIGH_SEVERITY_DETECTION:
            self._record("incident", run_id=after.run_id, attrs=attrs, actor=actor, required=False)

    # -- loading and refreshing --------------------------------------------------------

    def _kill_file_seen(self, run: Run) -> bool:
        return any(
            kill_file_present(path)
            for path in (
                self.home.kill_file,
                self.home.run_kill_file(run.run_id),
                workspace_kill_file(Path(run.workspace_root)),
            )
        )

    def _move(self, run: Run, to: RunState, reason: StateReason, actor: Actor) -> Run:
        """Apply one transition, persist it, revoke tokens if terminal, write records."""
        after = transition(run, to, reason, self.clock.now())
        with self.store.lock:
            self.store.put_run(after)
            if to in TERMINAL:
                self.store.revoke_tokens(run_id=run.run_id)
        if to in TERMINAL:
            # The state is latched in the store, so the per-run kill file no longer needs
            # to map to the workspace; removing the map keeps an old kill file from
            # blocking a later run there (killfiles.py).
            self.home.run_workspace_file(run.run_id).unlink(missing_ok=True)
        self._record_transition(run, after, actor)
        return after

    def refresh(self, run: Run) -> Run:
        """Latch kill files and apply a passed deadline. Terminal runs never change."""
        if run.terminal:
            return run
        if self._kill_file_seen(run):
            return self._move(run, RunState.KILLED, StateReason.KILL_FILE, DAEMON)
        if run.deadline_passed(self.clock.now()):
            return self._move(run, RunState.EXPIRED, StateReason.DEADLINE, DAEMON)
        return run

    def get(self, run_id: str) -> Run:
        """The run, refreshed. Raises ``run_not_found``."""
        with self.store.lock:
            run = self.store.get_run(run_id)
            if run is None:
                raise ApiError("run_not_found", "no run with that id", run_id=run_id)
            return self.refresh(run)

    def live_runs(self) -> list[Run]:
        """Every active or paused run, refreshed (some may become terminal)."""
        with self.store.lock:
            return [self.refresh(r) for r in self.store.runs_in_states(LIVE)]

    def run_for_workspace(self, workspace: str) -> Run:
        """The live run in a workspace, else the latest run there. Raises ``run_not_found``."""
        root = str(Path(workspace).resolve())
        with self.store.lock:
            live = [self.refresh(r) for r in self.store.runs_for_root(root_sha256(root), LIVE)]
            live = [r for r in live if not r.terminal]
            if live:
                return live[-1]
            every = self.store.runs_for_root(root_sha256(root), RunState)
        if not every:
            raise ApiError("run_not_found", "no run in that workspace")
        return every[-1]

    # -- start -------------------------------------------------------------------------

    def _refuse_if_killed(self, root: str) -> None:
        if kill_file_present(self.home.kill_file):
            raise ApiError(
                "run_not_active",
                f"a global kill file exists at {self.home.kill_file}; remove it to start runs",
                state="killed",
                reason="global_kill",
            )
        if kill_file_present(workspace_kill_file(Path(root))):
            raise ApiError(
                "run_not_active",
                "this workspace has a kill file; remove it to start runs",
                state="killed",
                reason="workspace_kill",
            )

    def _refuse_if_busy(self, root_hash: str, task_sha256: str) -> None:
        """One live run per workspace, and one per task-file hash (threat model X1)."""
        with self.store.lock:
            for run in self.store.runs_for_root(root_hash, LIVE):
                if not self.refresh(run).terminal:
                    raise ApiError(
                        "run_exists", "this workspace already has a run", run_id=run.run_id
                    )
            for run in self.store.runs_for_task(task_sha256, LIVE):
                if not self.refresh(run).terminal:
                    raise ApiError(
                        "run_exists", "a run for this task file is already live", run_id=run.run_id
                    )

    def _prepare_start(
        self, workspace: str, task_path: str
    ) -> tuple[str, str, Any, ResolvedLimits, int, str]:
        root_path = Path(workspace)
        if not root_path.is_absolute():
            raise ApiError("invalid_params", "workspace must be an absolute path")
        if not root_path.is_dir():
            raise ApiError("invalid_params", "workspace is not a directory")
        root = str(root_path.resolve())
        self._refuse_if_killed(root)
        root_hash = root_sha256(root)
        policy = self.store.approved_policy(root_hash)
        if policy is None:
            raise ApiError(
                "policy_unapproved",
                "no applied policy for this workspace; run 'krewkal policy apply' first",
            )
        task = self.task_loader.load(root, task_path)
        try:
            limits = resolve_limits(policy.doc, task.front_matter)
        except LimitsError as exc:
            raise ApiError(
                "task_invalid",
                ("the task file asks for more than the policy allows: " + "; ".join(exc.problems))[
                    :600
                ],
                problems=exc.problems,
            ) from exc
        self._refuse_if_busy(root_hash, task.sha256)
        return root, root_hash, task, limits, policy.policy_version, policy.sha256

    def start(self, workspace: str, task_path: str, *, via: Via, caller: Caller) -> Run:
        """Start a run (presence required). Returns the new run."""
        root, root_hash, task, limits, policy_version, policy_sha = self._prepare_start(
            workspace, task_path
        )
        facts = {
            "workspace_sha256": root_hash,
            "task_sha256": task.sha256,
            "policy_sha256": policy_sha,
            "caps": limits.caps.to_dict(),
            "deadline": limits.deadline,
            "egress": list(limits.egress),
            "scope_write": list(limits.scope_write),
            "scope_scratch": list(limits.scope_scratch),
            "freeze": limits.freeze,
            "channels": list(limits.channels),
        }
        self.presence.require(
            action="run_start",
            target=root_hash,
            summary=start_summary(task.title, task.sha256, limits),
            facts=facts,
            client_kind=caller.client_kind,
            peer_pid=caller.peer_pid,
        )
        # The prompt can take minutes: check everything again before committing.
        self._refuse_if_killed(root)
        with self.store.lock:
            current = self.store.approved_policy(root_hash)
            if current is None or current.sha256 != policy_sha:
                raise ApiError("policy_unapproved", "the policy changed during the prompt")
            self._refuse_if_busy(root_hash, task.sha256)
            now = self.clock.now()
            run = new_run(
                run_id=new_id("run", now),
                workspace_root=root,
                workspace_root_sha256=root_hash,
                task=TaskRef(
                    task_id=task_id_for(task.rel_path),
                    path=task.rel_path,
                    sha256=task.sha256,
                    format=task.format,
                    title=task.title,
                ),
                policy_sha256=policy_sha,
                policy_version=policy_version,
                started_by=StartedBy(
                    os_user=caller.os_user[:64], uid=caller.uid, presence="os_auth", via=via
                ),
                now=now,
                deadline=parse_duration(limits.deadline),
                deadline_duration=limits.deadline,
                caps=limits.caps,
            )
            attrs: dict[str, Any] = {
                "krewkal.task.sha256": task.sha256,
                "krewkal.policy.sha256": policy_sha,
                "krewkal.policy.version": policy_version,
                "krewkal.presence.method": self.presence.checker.method,
            }
            if caller.peer_pid is not None:
                attrs["process.pid"] = caller.peer_pid
            self._record(
                "run.started",
                run_id=run.run_id,
                attrs=attrs,
                actor=Actor(kind="person", os_user=caller.os_user[:64]),
                required=True,
            )
            self.store.put_run(run)
            self.store.put_run_context(
                run.run_id,
                {
                    "scope_write": list(limits.scope_write),
                    "scope_scratch": list(limits.scope_scratch),
                    "egress": list(limits.egress),
                    "freeze": limits.freeze,
                    "channels": list(limits.channels),
                    "task_text": getattr(task, "text", ""),
                    "acceptance_criteria": list(getattr(task, "acceptance_criteria", ())),
                    "reference_paths": list(getattr(task, "reference_paths", ())),
                },
            )
        run_dir = self.home.run_kill_file(run.run_id).parent
        run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(self.home.run_workspace_file(run.run_id), root + "\n", mode=0o600)
        return run

    # -- person-triggered transitions --------------------------------------------------

    def pause(self, run_id: str, actor: Actor) -> Run:
        """Pause an active run. A run that is already paused is returned unchanged."""
        with self.store.lock:
            run = self.get(run_id)
            if run.state is RunState.PAUSED:
                return run
            self._require_live(run)
            return self._move(run, RunState.PAUSED, StateReason.PERSON_PAUSE, actor)

    def kill(self, run_id: str, actor: Actor) -> Run:
        """Kill a run. Writes the per-run kill file first, so the kill survives a daemon
        crash and the hook shim sees it without the daemon (run.md section 4)."""
        with self.store.lock:
            run = self.get(run_id)
            if run.terminal:
                return run
            kill_path = self.home.run_kill_file(run_id)
            kill_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write(kill_path, b"", mode=0o600)
            return self._move(run, RunState.KILLED, StateReason.PERSON_KILL, actor)

    def end(self, run_id: str, actor: Actor, caller: Caller | None = None) -> Run:
        """End a live run. Ending needs presence (human-presence.md section 1).

        After a normal end the workspace has no run, so its calls go to the ``no_run``
        setting and the run's caps, deadline and rules stop applying. For a paused run that
        lifts the pause, the same effect as ``run resume`` (action ``run_end_paused``,
        ADR 0020). For an active run it lifts the caps and rules (action ``run_end``,
        ADR 0028): without the check an agent could call ``run.end`` on the admin socket
        and carry on unlimited.
        """
        with self.store.lock:
            run = self.get(run_id)
            self._require_live(run)
        if run.state is RunState.PAUSED:
            action = "run_end_paused"
            summary = (
                f"End KrewKal run {run_id} ({run.task.title}), paused for "
                f"{run.state_reason.value}. Its limits stop applying in this workspace."
            )
        else:
            action = "run_end"
            summary = (
                f"End KrewKal run {run_id} ({run.task.title}), active. Its caps, deadline "
                "and rules stop applying in this workspace."
            )
        self.presence.require(
            action=action,
            target=run_id,
            summary=summary,
            facts={"run_id": run_id, "state_changed_at": iso_ms(run.state_changed_at)},
            client_kind=caller.client_kind if caller else "cli",
            peer_pid=caller.peer_pid if caller else None,
            run_id=run_id,
        )
        with self.store.lock:
            again = self.get(run_id)
            if again.state_changed_at != run.state_changed_at:
                raise ApiError(
                    "run_not_active", "the run changed during the prompt", state=again.state.value
                )
            return self._move(again, RunState.ENDED, StateReason.PERSON_END, actor)

    def resume(self, run_id: str, caller: Caller) -> Run:
        """Resume a paused run (presence required)."""
        run = self._check_resumable(run_id)
        self.presence.require(
            action="run_resume",
            target=run_id,
            summary=(
                f"Resume KrewKal run {run_id} ({run.task.title}); paused for "
                f"{run.state_reason.value}; deadline {iso_ms(run.deadline_at)}"
            ),
            facts={"run_id": run_id, "state_changed_at": iso_ms(run.state_changed_at)},
            client_kind=caller.client_kind,
            peer_pid=caller.peer_pid,
            run_id=run_id,
        )
        with self.store.lock:
            again = self._check_resumable(run_id)
            if again.state_changed_at != run.state_changed_at:
                raise ApiError(
                    "run_not_active", "the run changed during the prompt", state=again.state.value
                )
            actor = Actor(kind="person", os_user=caller.os_user[:64])
            return self._move(again, RunState.ACTIVE, StateReason.PERSON_RESUME, actor)

    def _check_resumable(self, run_id: str) -> Run:
        with self.store.lock:
            run = self.get(run_id)
            if run.state is RunState.EXPIRED:
                raise ApiError(
                    "deadline_passed", "the run's deadline has passed", state=run.state.value
                )
            if run.state is not RunState.PAUSED:
                raise ApiError(
                    "run_not_active", "only a paused run can be resumed", state=run.state.value
                )
            if run.state_reason is StateReason.CAP_REACHED:
                raise ApiError(
                    "cap_exceeded",
                    "the run was paused at a cap and counters never reset; end or kill it",
                    cap="total",
                )
            return run

    @staticmethod
    def _require_live(run: Run) -> None:
        if run.terminal:
            raise ApiError("run_not_active", "the run has finished", state=run.state.value)

    # -- daemon-triggered transitions --------------------------------------------------

    def system_pause(self, run_id: str, reason: StateReason) -> Run:
        """Pause for a cap, drift, policy rule, detection or heartbeat gap."""
        if reason not in SYSTEM_PAUSE_REASONS:
            raise ValueError(f"{reason.value} is not a system pause reason")
        with self.store.lock:
            run = self.get(run_id)
            if run.state is not RunState.ACTIVE:
                return run
            return self._move(run, RunState.PAUSED, reason, DAEMON)

    def system_kill(self, run_id: str, reason: StateReason) -> Run:
        """Kill for a policy rule or a high-severity detection."""
        if reason not in SYSTEM_KILL_REASONS:
            raise ValueError(f"{reason.value} is not a system kill reason")
        with self.store.lock:
            run = self.get(run_id)
            if run.terminal:
                return run
            return self._move(run, RunState.KILLED, reason, DAEMON)

    # -- checks on every call (run.md section 3, steps 3 to 6) -------------------------

    def check_call(self, run_id: str, agent_ref: str | None, kind: CallKind) -> Run:
        """Check state, deadline and caps for one counted call, then count it.

        Per-agent caps deny and leave the run active. Total caps deny and pause the run.
        A denied call is not counted.
        """
        with self.store.lock:
            run = self.get(run_id)
            if run.state is not RunState.ACTIVE:
                code = "deadline_passed" if run.state is RunState.EXPIRED else "run_not_active"
                raise ApiError(code, f"the run is {run.state.value}", state=run.state.value)
            member = run.member(agent_ref) if agent_ref is not None else None
            if agent_ref is not None and member is None:
                raise ApiError("not_permitted", "the agent is not a member of this run")
            verdict = check_caps(run, member, kind)
            if not verdict.ok:
                if verdict.pause_run:
                    self.system_pause(run_id, StateReason.CAP_REACHED)
                self._record(
                    "alert",
                    run_id=run_id,
                    attrs={"error.type": "cap_exceeded", "krewkal.cap.name": str(verdict.cap)},
                    required=False,
                )
                raise ApiError("cap_exceeded", f"{verdict.cap} reached", cap=verdict.cap)
            counted = count_call(run, member, kind)
            self.store.put_run(counted)
            return counted

    # -- agents and tokens (run.md section 5) ------------------------------------------

    def register(  # noqa: PLR0913 - mirrors the agent.register params
        self,
        *,
        tool: str,
        session_id: str,
        reported_agent_id: str,
        cwd: str,
        agent_type: str | None = None,
        model: str | None = None,
        tool_version: str | None = None,
        parent_agent_ref: str | None = None,
    ) -> Registration:
        """Join the live run whose workspace contains ``cwd`` and issue a token."""
        if tool not in TOOLS:
            raise ApiError("invalid_params", "unknown tool", field="tool")
        _check_ident("session_id", session_id)
        _check_ident("reported_agent_id", reported_agent_id)
        _check_ident("agent_type", agent_type, required=False)
        _check_ident("model", model, required=False)
        _check_ident("tool_version", tool_version, required=False)
        if not os.path.isabs(cwd):
            raise ApiError("invalid_params", "cwd must be absolute", field="cwd")
        with self.store.lock:
            run = self._run_for_cwd(cwd)
            if run.state is not RunState.ACTIVE:
                raise ApiError(
                    "run_not_active", f"the run is {run.state.value}", state=run.state.value
                )
            existing = next(
                (
                    m
                    for m in run.members
                    if (m.tool, m.session_id, m.reported_agent_id)
                    == (tool, session_id, reported_agent_id)
                    and m.status == "active"
                ),
                None,
            )
            now = self.clock.now()
            if existing is None:
                if not can_join(run):
                    active = sum(1 for m in run.members if m.status == "active")
                    raise ApiError(
                        "cap_exceeded",
                        f"max_agents reached: {active} active members of "
                        f"{run.caps.max_agents}; a member leaves when its session ends",
                        cap="max_agents",
                    )
                if parent_agent_ref is not None and run.member(parent_agent_ref) is None:
                    parent_agent_ref = None
                member = Member(
                    agent_ref=new_id("agt", now),
                    run_id=run.run_id,
                    tool=tool,
                    reported_agent_id=reported_agent_id,
                    session_id=session_id,
                    joined_at=now,
                    tool_version=tool_version,
                    model=model,
                    agent_type=agent_type,
                    parent_agent_ref=parent_agent_ref,
                )
                run = add_member(run, member)
                self.store.put_run(run)
                attrs: dict[str, Any] = {
                    "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.id": reported_agent_id,
                    "gen_ai.conversation.id": session_id,
                }
                if agent_type is not None:
                    attrs["gen_ai.agent.name"] = agent_type
                if model is not None:
                    attrs["gen_ai.request.model"] = model
                self._record(
                    "agent.registered",
                    run_id=run.run_id,
                    attrs=attrs,
                    actor=Actor(kind="agent", agent_ref=member.agent_ref, tool=tool),
                    required=False,
                )
            else:
                member = existing
                self.store.revoke_tokens(agent_ref=member.agent_ref)
            token = b64url(secrets.token_bytes(32))
            self.store.add_token(token_hash(token), member.agent_ref, run.run_id, iso_ms(now))
            return Registration(
                agent_ref=member.agent_ref,
                agent_token=token,
                run_id=run.run_id,
                task_id=run.task.task_id,
            )

    def run_at(self, cwd: str) -> Run | None:
        """The run that governs hook calls in ``cwd``, refreshed, or None.

        A live run whose workspace contains ``cwd`` wins; refreshing latches kill files
        and passed deadlines, so it may have just become killed or expired. With no live
        run, the most recent run there is returned only if it was killed or expired, so
        that workspace stays blocked until a person starts a new run. After a run that
        ended normally there is no run. With nested workspaces the innermost one wins.
        """
        real = os.path.realpath(cwd)

        def rank(run: Run) -> tuple[int, datetime]:
            return (len(run.workspace_root), run.started_at)

        with self.store.lock:
            covering = [
                run
                for run in self.store.runs_in_states(RunState)
                if _is_within(real, run.workspace_root)
            ]
            live = [run for run in covering if run.state in LIVE]
            if live:
                return self.refresh(max(live, key=rank))
            if not covering:
                return None
            latest = max(covering, key=rank)
            stopped = latest.state in (RunState.KILLED, RunState.EXPIRED)
            return latest if stopped else None

    def run_for_hook(self, cwd: str, tool: str, session_id: str | None) -> Run | None:
        """The run that governs a hook call (run.md section 3, step 3), refreshed, or None.

        A session joins a run when it calls in from the run's workspace, and the binding
        is kept in the store. Later calls from that session stay with the run wherever the
        session's working directory moves, so an agent cannot leave a paused or killed run
        (or its caps) with ``cd /tmp``. A live run covering ``cwd`` wins and rebinds the
        session; a run that ended normally releases it. Sessions the tool does not name
        (``unknown``) are never bound, so unrelated sessions are never mixed up.
        """
        key = _session_key(tool, session_id)
        with self.store.lock:
            here = self.run_at(cwd)
            if here is not None and here.state in LIVE:
                if key is not None and self.store.meta_get(key) != here.run_id:
                    self.store.meta_set(key, here.run_id)
                return here
            bound_id = self.store.meta_get(key) if key is not None else None
            bound = self.store.get_run(bound_id) if bound_id else None
            if bound is not None:
                bound = self.refresh(bound)
                if bound.state is not RunState.ENDED:
                    return bound
            return here

    def _run_for_cwd(self, cwd: str) -> Run:
        matches = [
            run
            for run in self.live_runs()
            if not run.terminal and _is_within(os.path.realpath(cwd), run.workspace_root)
        ]
        if len(matches) != 1:
            raise ApiError("run_not_found", "no single live run covers this directory")
        return matches[0]

    def run_scope(self, run_id: str) -> dict[str, list[str]]:
        """The write scope and channels a run started with (empty when not recorded)."""
        data = self.store.run_context(run_id) or {}
        return {
            "scope_write": [str(x) for x in data.get("scope_write", [])],
            "scope_scratch": [str(x) for x in data.get("scope_scratch", [])],
            "channels": [str(x) for x in data.get("channels", ["board"])],
        }

    def authenticate(self, token: str) -> tuple[Run, Member]:
        """The run and membership a token belongs to. Raises ``token_invalid`` or
        ``token_revoked``. Tokens older than 24 h are revoked on use."""
        if not isinstance(token, str) or not token or len(token) > 128:
            raise ApiError("token_invalid", "bad agent token")
        with self.store.lock:
            row = self.store.get_token(token_hash(token))
            if row is None:
                raise ApiError("token_invalid", "unknown agent token")
            if row.revoked:
                raise ApiError("token_revoked", "the agent token was revoked")
            if self.clock.now() - parse_ts(row.issued_at) >= TOKEN_TTL:
                self.store.revoke_tokens(agent_ref=row.agent_ref)
                raise ApiError("token_revoked", "the agent token is older than 24 hours")
            run = self.get(row.run_id)
            if run.terminal:
                raise ApiError("token_revoked", "the run has finished", state=run.state.value)
            member = run.member(row.agent_ref)
            if member is None or member.status != "active":
                raise ApiError("token_revoked", "the membership is not active")
            return run, member

    def revoke_member(self, run_id: str, agent_ref: str) -> Run:
        """Revoke one membership and its tokens (status change only)."""
        with self.store.lock:
            run = self.get(run_id)
            member = run.member(agent_ref)
            if member is None:
                raise ApiError("not_permitted", "no such member")
            if member.status != "active":
                return run
            self.store.revoke_tokens(agent_ref=agent_ref)
            run = replace_member(run, replace(member, status="revoked"))
            self.store.put_run(run)
        self._record(
            "agent.revoked",
            run_id=run_id,
            attrs={},
            actor=Actor(kind="agent", agent_ref=agent_ref, tool=member.tool),
            required=False,
        )
        return run

    # -- timer, heartbeat and gap check (run.md section 6) -----------------------------

    def tick(self) -> list[Run]:
        """Apply kill files and deadlines to every live run, and write a heartbeat at
        most every 30 s while a run is active. Called by the daemon at least every 1 s."""
        runs = self.live_runs()
        now = self.clock.now()
        active = any(r.state is RunState.ACTIVE for r in runs)
        due = self._last_heartbeat is None or now - self._last_heartbeat >= HEARTBEAT_INTERVAL
        if active and due:
            self._record("heartbeat", run_id=None, attrs={}, required=False)
            self._last_heartbeat = now
            self.store.meta_set(META_LAST_HEARTBEAT, iso_ms(now))
        return runs

    def _max_gap_s(self, run: Run) -> int:
        policy = self.store.approved_policy(run.workspace_root_sha256)
        value = None
        if policy is not None:
            heartbeat = policy.doc.get("heartbeat")
            if isinstance(heartbeat, dict):
                value = heartbeat.get("max_gap_s")
        return int(value) if isinstance(value, int) and value > 0 else DEFAULT_MAX_GAP_S

    def check_heartbeat_gap(self) -> list[str]:
        """On daemon start: pause each active run whose heartbeat gap exceeds its
        policy's ``heartbeat.max_gap_s``. Returns the paused run ids.

        The gap is measured from the later of the last heartbeat and the moment the run
        became active, so a run started after a long idle spell is not paused."""
        last = self.store.meta_get(META_LAST_HEARTBEAT)
        if last is None:
            return []
        last_at = parse_ts(last)
        now = self.clock.now()
        paused: list[str] = []
        for run in self.live_runs():
            if run.state is not RunState.ACTIVE:
                continue
            # A run that became active after the last heartbeat was not running then.
            gap = now - max(last_at, run.state_changed_at)
            if gap.total_seconds() <= self._max_gap_s(run):
                continue
            self._record(
                "heartbeat.gap",
                run_id=run.run_id,
                attrs={"krewkal.heartbeat.gap_s": int(gap.total_seconds())},
                required=False,
            )
            self.system_pause(run.run_id, StateReason.HEARTBEAT_GAP)
            paused.append(run.run_id)
        return paused
