"""Local API methods for the first daemon slice (docs/contracts/local-api.md).

Two sockets (ADR 0006, threat model X5):

- the **decision socket** serves hooks, MCP and SDK clients: health, ``hook.decide``,
  ``hook.context``, ``run.status``, ``run.pause`` and ``run.kill``. Stopping is always
  allowed.
- the **admin socket** serves the CLI and console: everything above plus the methods that
  start or resume runs, grant approvals and repair hooks. A Box profile can allow the
  decision socket alone.

Each method also lists the client kinds allowed to call it. ``client.kind`` is
self-declared and limits mistakes only; presence is the real control for methods that
lower safety, and the caller can never pass a presence result.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from krewkal.connectors.shim.killfiles import kill_reason
from krewkal.core.clock import Clock, SystemClock
from krewkal.core.errors import ApiError
from krewkal.core.ids import iso_ms, parse_ts
from krewkal.core.paths import KrewkalHome, atomic_write
from krewkal.core.presence.actions import Action
from krewkal.core.presence.request import PresenceRequest
from krewkal.core.presence.service import MemorySink, PresenceService, os_user
from krewkal.daemon.runs import RunRegistry, load_task
from krewkal.policy import engine, self_protection
from krewkal.policy.approvals import ApprovalStore, request_sha256
from krewkal.policy.outcomes import Match

SocketKind = Literal["decision", "admin"]
ALL_KINDS = frozenset({"shim", "mcp", "cli", "sdk", "console"})
ADMIN_KINDS = frozenset({"cli", "console"})
EVENTS = frozenset(
    {
        "session_start",
        "subagent_start",
        "subagent_stop",
        "pre_tool",
        "post_tool",
        "permission_request",
        "user_prompt",
        "stop",
        "task_created",
        "task_completed",
        "teammate_idle",
        "session_end",
    }
)
TOOL_NAMES = frozenset(
    {
        "shell",
        "file_read",
        "file_write",
        "file_edit",
        "file_delete",
        "mcp",
        "web_fetch",
        "web_search",
        "subagent_spawn",
        "send_message",
        "other",
    }
)
MAX_CONTEXT = 9000


@dataclass(frozen=True)
class Caller:
    """Who is calling: socket, declared client kind and peer pid."""

    socket: SocketKind
    kind: str
    pid: int | None


@dataclass(frozen=True)
class Method:
    """One API method: handler, allowed client kinds and sockets."""

    handler: Callable[[dict[str, Any], Caller], Any]
    kinds: frozenset[str]
    decision_socket: bool


def _require_str(params: dict[str, Any], key: str) -> str:
    value = params.get(key)
    if not isinstance(value, str) or not value:
        raise ApiError("invalid_params", f"'{key}' must be a non-empty string.")
    return value


def validate_event(event: Any) -> dict[str, Any]:
    """Structural checks on a normalized hook event; ``invalid_params`` on failure."""
    if not isinstance(event, dict) or event.get("schema") != "krewkal.hook_event/1":
        raise ApiError("invalid_params", "event is not a krewkal.hook_event/1 object.")
    if event.get("event") not in EVENTS or event.get("path") not in (
        "context",
        "policy",
        "observe",
    ):
        raise ApiError("invalid_params", "unknown event or path.")
    cwd = event.get("cwd")
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        raise ApiError("invalid_params", "cwd must be absolute.")
    tool_event = event["event"] in ("pre_tool", "post_tool", "permission_request")
    if tool_event and (
        event.get("tool_name") not in TOOL_NAMES or not isinstance(event.get("tool_input"), dict)
    ):
        raise ApiError("invalid_params", "tool events need tool_name and tool_input.")
    if event["event"] in ("pre_tool", "permission_request") and event["path"] != "policy":
        raise ApiError("invalid_params", "tool permission events use the policy path.")
    return event


def _disable_all_hooks_sources(cwd: str, user_home: str) -> list[str]:
    """Non-managed Claude Code settings files that set ``disableAllHooks`` (X6)."""
    candidates = [
        os.path.join(cwd, ".claude", "settings.json"),
        os.path.join(cwd, ".claude", "settings.local.json"),
        os.path.join(user_home, ".claude", "settings.json"),
    ]
    found = []
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("disableAllHooks") is True:
            found.append(path)
    return found


@dataclass
class Daemon:
    """The daemon's state and method handlers."""

    home: KrewkalHome
    presence: PresenceService
    clock: Clock = field(default_factory=SystemClock)
    records: MemorySink = field(default_factory=MemorySink)
    user_home: str = field(default_factory=lambda: os.path.expanduser("~"))
    started: float = field(default_factory=time.monotonic)
    no_run: engine.NoRun = "guide"
    policy_rules: Callable[[dict[str, Any]], list[Match]] = field(default=lambda event: [])
    """Policy-file rule matches for an event; filled in by the policy slice."""

    def __post_init__(self) -> None:
        self.runs = RunRegistry(self.home)
        self.runs.load()
        self.approvals = ApprovalStore()
        self.methods: dict[str, Method] = {
            "daemon.health": Method(self.health, ALL_KINDS, True),
            "hook.decide": Method(self.hook_decide, frozenset({"shim"}), True),
            "hook.context": Method(self.hook_context, frozenset({"shim"}), True),
            "run.status": Method(self.run_status, ALL_KINDS, True),
            "run.pause": Method(self.run_pause, ALL_KINDS - {"shim"}, True),
            "run.kill": Method(self.run_kill, ALL_KINDS - {"shim"}, True),
            "run.start": Method(self.run_start, ADMIN_KINDS, False),
            "run.resume": Method(self.run_resume, ADMIN_KINDS, False),
            "run.end": Method(self.run_end, ADMIN_KINDS, False),
            "approval.list": Method(self.approval_list, ADMIN_KINDS, False),
            "approval.grant": Method(self.approval_grant, ADMIN_KINDS, False),
            "approval.deny": Method(self.approval_deny, ADMIN_KINDS, False),
            "doctor.fix": Method(self.doctor_fix, frozenset({"cli"}), False),
        }

    # -- dispatch ---------------------------------------------------------------------

    def dispatch(self, method: str, params: Any, socket: SocketKind, pid: int | None) -> Any:
        """Run one method for one caller. Raises ``ApiError``."""
        entry = self.methods.get(method)
        if entry is None:
            raise ApiError("method_not_found", f"Unknown method {method}.")
        if not isinstance(params, dict):
            raise ApiError("invalid_params", "params must be an object.")
        client = params.get("client")
        kind = client.get("kind") if isinstance(client, dict) else None
        if kind not in ALL_KINDS:
            raise ApiError("invalid_params", "params.client.kind is required.")
        if kind not in entry.kinds:
            raise ApiError("not_permitted", f"{method} is not open to {kind} clients.")
        if socket == "decision" and not entry.decision_socket:
            raise ApiError("not_permitted", f"{method} is only served on the admin socket.")
        return entry.handler(params, Caller(socket, str(kind), pid))

    def _now(self) -> datetime:
        return self.clock.now()

    def _record(self, type_: str, run_id: str | None, attrs: dict[str, Any]) -> None:
        self.records.append(type_, run_id=run_id, actor={"kind": "daemon"}, attrs=attrs)

    def _transition(self, run_id: str, to: str, reason: str) -> dict[str, Any]:
        before = self.runs.get(run_id)["state"]
        run = self.runs.transition(run_id, to, reason, self._now())
        self._record("run.state_changed", run_id, {"from": before, "to": to, "reason": reason})
        return run

    def _resolve(self, params: dict[str, Any], *, expire: bool = True) -> dict[str, Any]:
        run_id = params.get("run_id")
        if not (isinstance(run_id, str) and run_id):
            workspace = params.get("workspace")
            found = None
            if isinstance(workspace, str) and workspace.startswith("/"):
                found = self.runs.for_cwd(os.path.realpath(workspace))
            if found is None:
                raise ApiError("run_not_found", "No run here.")
            run_id = found["run_id"]
        if not expire:
            return self.runs.get(run_id)
        before = self.runs.get(run_id)["state"]
        run = self.runs.expire_if_due(run_id, self._now())
        if run["state"] != before:
            self._record(
                "run.state_changed", run_id, {"from": before, "to": "expired", "reason": "deadline"}
            )
        return run

    def _latch_kill_files(self, cwd: str) -> bool:
        """See kill files for ``cwd``; move the matching run to killed (latched)."""
        if kill_reason(str(self.home.root), cwd) is None:
            return False
        run = self.runs.for_cwd(cwd)
        if run is not None and run["state"] in ("active", "paused"):
            self._transition(run["run_id"], "killed", "kill_file")
        return True

    # -- methods ----------------------------------------------------------------------

    def health(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``daemon.health``."""
        return {
            "status": "ok",
            "uptime_s": int(time.monotonic() - self.started),
            "chain_head_seq": 0,
            "runs_active": self.runs.active_count(),
        }

    def _places(self, workspace: str | None) -> self_protection.Places:
        return self_protection.Places(
            krewkal_home=os.path.normpath(str(self.home.root)),
            user_home=os.path.normpath(self.user_home),
            workspace=workspace,
        )

    def hook_decide(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``hook.decide``: run checks and the decision engine."""
        event = validate_event(params.get("event"))
        now = self._now()
        if event["path"] != "policy":
            self._record("hook.observed", None, {"event": event["event"], "tool": event["tool"]})
            decision, _ = engine.decide(
                engine.EngineInput(event, None, self._places(None), now, no_run="proceed")
            )
            return decision
        cwd = os.path.normpath(event["cwd"])
        killed = self._latch_kill_files(cwd)
        run = self.runs.for_cwd(cwd)
        view = None
        if run is not None:
            view = engine.RunView(
                run["run_id"],
                run["state"],
                parse_ts(run["deadline"]["at"]),
                run["workspace"]["root"],
            )
        inp = engine.EngineInput(
            event,
            view,
            self._places(view.workspace_root if view else None),
            now,
            no_run=self.no_run,
            kill_file_seen=killed,
            rule_matches=tuple(self.policy_rules(event)) if view is not None else (),
        )
        decision, evaluation = engine.decide(inp)
        approval_id = None
        if decision["outcome"] == "confirm" and view is not None:
            approval_id = self._confirm(decision, event, view.run_id, now)
        if evaluation.run_transition == "expired" and view is not None:
            self._transition(view.run_id, "expired", "deadline")
        attrs: dict[str, Any] = {
            "decision_id": decision["decision_id"],
            "outcome": decision["outcome"],
            "rule_ids": decision["rule_ids"],
            "event": event["event"],
            "tool": event["tool"],
            "tool_name": event.get("tool_name", ""),
            "raw_sha256": event.get("raw_sha256", ""),
            "latency_us": decision["latency_us"],
        }
        if approval_id is not None:
            attrs["approval_id"] = approval_id
        self._record("decision", view.run_id if view else None, attrs)
        return decision

    def _confirm(
        self, decision: dict[str, Any], event: dict[str, Any], run_id: str, now: datetime
    ) -> str | None:
        """Use a granted approval for this exact call, or open one (decision.md section 6).

        Returns the approval id when a grant was used; the decision is then proceed.
        """
        agent_ref = f"{event['session_id']}/{event['agent_id']}"
        tool_name = str(event.get("tool_name"))
        tool_input = event.get("tool_input")
        digest = request_sha256(run_id, agent_ref, tool_name, tool_input)
        used = self.approvals.consume(run_id, agent_ref, digest, now)
        if used is not None:
            decision.update(outcome="proceed", reason="", severity=decision["severity"])
            return used
        summary = json.dumps(tool_input, sort_keys=True, ensure_ascii=True)[:200]
        approval = self.approvals.create(
            run_id=run_id,
            agent_ref=agent_ref,
            tool_name=tool_name,
            tool_input=tool_input,
            summary=summary,
            now=now,
        )
        decision["reason"] = (
            f"Waiting for a person to approve this call ({approval.approval_id}). Do not "
            "retry until the person tells you. You can post a question on the board."
        )
        decision["confirm"] = {
            "approval_id": approval.approval_id,
            "request_sha256": approval.request_sha256,
            "expires_at": iso_ms(approval.expires_at),
        }
        return None

    def hook_context(self, params: dict[str, Any], caller: Caller) -> dict[str, str]:
        """``hook.context``: a short note about the run; empty when nothing applies."""
        event = validate_event(params.get("event"))
        cwd = os.path.normpath(event["cwd"])
        if self._latch_kill_files(cwd):
            return {"context": ""}
        lines = []
        run = self.runs.for_cwd(cwd)
        if run is not None:
            run = self.runs.expire_if_due(run["run_id"], self._now())
            if run["state"] == "active":
                lines.append(
                    f"KrewKal run {run['run_id']} is active for task "
                    f"'{run['task']['title']}' until {run['deadline']['at']}. The deadline "
                    "cannot be extended."
                )
            else:
                lines.append(
                    f"KrewKal run {run['run_id']} is {run['state']}. Tool calls are blocked."
                )
        if event["tool"] == "claude_code":
            sources = _disable_all_hooks_sources(cwd, self.user_home)
            if sources:
                lines.append(
                    "Warning for the person: disableAllHooks is set in "
                    + ", ".join(sources)
                    + ", which turns KrewKal's hooks off. Run `krewkal doctor`."
                )
        return {"context": "\n".join(lines)[:MAX_CONTEXT]}

    def run_status(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``run.status``."""
        return self._resolve(params)

    def run_pause(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``run.pause``: no presence; making a run safer is always allowed."""
        run = self._resolve(params)
        return self._transition(run["run_id"], "paused", "person_pause")

    def run_kill(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``run.kill``: writes the per-run kill file so the kill survives a crash."""
        run = self._resolve(params)
        kill = self.home.run_kill_file(run["run_id"])
        kill.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(kill, f"person_kill {iso_ms(self._now())}\n")
        if run["state"] == "killed":
            return run
        return self._transition(run["run_id"], "killed", "person_kill")

    def run_end(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``run.end``."""
        run = self._resolve(params)
        return self._transition(run["run_id"], "ended", "person_end")

    def run_start(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``run.start``: needs the presence check (X1)."""
        workspace_arg = _require_str(params, "workspace")
        task_arg = _require_str(params, "task_path")
        if not workspace_arg.startswith("/"):
            raise ApiError("invalid_params", "workspace must be an absolute path.")
        workspace = Path(os.path.realpath(workspace_arg))
        if not workspace.is_dir():
            raise ApiError("invalid_params", "workspace is not a directory.")
        if kill_reason(str(self.home.root), str(workspace)) in ("global", "workspace"):
            raise ApiError(
                "not_permitted", "A kill file is set. A person must remove it before a new run."
            )
        task = load_task(workspace, task_arg)
        self.runs.check_can_start(str(workspace), task)
        request = PresenceRequest(
            action=Action.RUN_START,
            target=task.rel_path,
            params={"workspace": str(workspace), "task": task.rel_path, "sha256": task.sha256},
            facts=(
                ("Task", task.title),
                ("Hash", task.sha256[7:19]),
                ("Workspace", str(workspace)),
                ("Deadline", "2h, cannot be extended"),
            ),
            client_kind=caller.kind,
            peer_pid=caller.pid,
        )
        grant = self.presence.require(request)
        self.presence.consume(grant)
        run = self.runs.create(
            workspace=str(workspace),
            task=task,
            os_user=os_user(),
            uid=os.getuid(),
            via="console" if caller.kind == "console" else "cli",
            now=self._now(),
        )
        self._record(
            "run.state_changed",
            run["run_id"],
            {"from": "none", "to": "active", "reason": "started", "presence": grant.method},
        )
        return run

    def run_resume(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``run.resume``: refused after a cap pause or the deadline; needs presence."""
        run = self.runs.get(self._resolve(params, expire=False)["run_id"])
        if run["state"] == "paused" and self._now() >= parse_ts(run["deadline"]["at"]):
            self._transition(run["run_id"], "expired", "deadline")
            raise ApiError("deadline_passed", "The deadline passed; the run has expired.")
        if run["state"] != "paused":
            raise ApiError("run_not_active", f"Run is {run['state']}.", state=run["state"])
        if run["state_reason"] == "cap_reached":
            raise ApiError("cap_exceeded", "A total cap was reached; end or kill the run.")
        if kill_reason(str(self.home.root), run["workspace"]["root"]) is not None:
            self._transition(run["run_id"], "killed", "kill_file")
            raise ApiError("run_not_active", "A kill file is set.", state="killed")
        request = PresenceRequest(
            action=Action.RUN_RESUME,
            target=run["run_id"],
            params={"run_id": run["run_id"]},
            facts=(("Task", run["task"]["title"]), ("Deadline", run["deadline"]["at"])),
            client_kind=caller.kind,
            peer_pid=caller.pid,
            run_id=run["run_id"],
        )
        grant = self.presence.require(request)
        self.presence.consume(grant)
        run = self.runs.expire_if_due(run["run_id"], self._now())
        if run["state"] == "expired":
            raise ApiError("deadline_passed", "The deadline passed; the run has expired.")
        return self._transition(run["run_id"], "active", "person_resume")

    def approval_list(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``approval.list``."""
        run_id = params.get("run_id") if isinstance(params.get("run_id"), str) else None
        items = self.approvals.list(self._now(), run_id)
        return {"items": [a.to_dict() for a in items]}

    def approval_grant(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``approval.grant``: presence shows the tool, the agent and an input summary."""
        approval_id = _require_str(params, "approval_id")
        item = self.approvals.get(approval_id, self._now())
        if item is None:
            raise ApiError("invalid_params", f"No approval {approval_id}.")
        if item.status != "pending":
            raise ApiError("not_permitted", f"Approval {approval_id} is {item.status}.")
        request = PresenceRequest(
            action=Action.APPROVE,
            target=approval_id,
            params={"approval_id": approval_id, "request_sha256": item.request_sha256},
            facts=(("Tool", item.tool_name), ("Agent", item.agent_ref), ("Input", item.summary)),
            client_kind=caller.kind,
            peer_pid=caller.pid,
            run_id=item.run_id,
        )
        grant = self.presence.require(request)
        self.presence.consume(grant)
        self.approvals.set_status(approval_id, "granted")
        self._record(
            "approval.granted", item.run_id, {"approval_id": approval_id, "self_approval": True}
        )
        return {"approval_id": approval_id, "granted_at": iso_ms(self._now())}

    def approval_deny(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``approval.deny``: refusing never needs presence."""
        approval_id = _require_str(params, "approval_id")
        if self.approvals.get(approval_id, self._now()) is None:
            raise ApiError("invalid_params", f"No approval {approval_id}.")
        self.approvals.set_status(approval_id, "denied")
        return {"approval_id": approval_id}

    def doctor_fix(self, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """``doctor.fix``: presence first; repairs arrive with the connectors."""
        request = PresenceRequest(
            action=Action.DOCTOR_FIX,
            target="hooks",
            params={"tools": params.get("tools") or []},
            client_kind=caller.kind,
            peer_pid=caller.pid,
        )
        grant = self.presence.require(request)
        self.presence.consume(grant)
        return {"repaired": []}
