"""Local API handlers beyond the run methods: hooks, approvals, policy, verify, doctor.

These are served by the core daemon (:mod:`krewkal.core.daemon`) and use its run
manager, store, presence gate and record sink. Contracts: local-api.md section 3,
decision.md, policy.md section 3, human-presence.md, recorder.md section 7.

Every decision on a policy path is written to the recorder as a ``decision`` record
before it is returned. If the record cannot be written the call fails with
``recorder_unavailable``, and the hook shim turns any error into a deny, so a call is
never allowed without its record.

Presence-gated methods here: ``approval.grant``, ``policy.apply`` and ``doctor.fix``.
Refusing (``approval.deny``) never needs presence.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from krewkal.board.run import Run, RunState, StateReason
from krewkal.connectors.shim.killfiles import kill_reason
from krewkal.core.errors import ApiError
from krewkal.core.ids import iso_ms
from krewkal.core.runs import root_sha256
from krewkal.core.seams import DAEMON, Actor
from krewkal.core.store import ApprovedPolicy
from krewkal.policy import engine, self_protection
from krewkal.policy.approvals import ApprovalStore, request_sha256
from krewkal.policy.policy_file import PolicyError, read_policy, rule_summary
from krewkal.policy.rules import alert_rule_ids, evaluate_rules, unevaluated_kinds
from krewkal.recorder import verify_local
from krewkal.roi.handlers import trial_policy

if TYPE_CHECKING:
    from krewkal.core.daemon import Context, Daemon, Handler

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
        "board",
        "other",
    }
)
COUNTED_EVENTS = frozenset({"pre_tool"})
MAX_CONTEXT = 9000
REASON_CAP = "A KrewKal cap for this run was reached ({cap}). Stop and tell the person."


@dataclass
class HookState:
    """State the hook and approval handlers keep in the daemon process."""

    approvals: ApprovalStore
    user_home: str
    no_run: engine.NoRun = "guide"


def _state(daemon: Daemon) -> HookState:
    return daemon.hook_state


def _str(params: Mapping[str, Any], key: str) -> str:
    value = params.get(key)
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ApiError("invalid_params", f"{key} must be a non-empty string", field=key)
    return value


def validate_event(event: Any) -> dict[str, Any]:
    """Structural checks on a normalized hook event; ``invalid_params`` on failure."""
    if not isinstance(event, dict) or event.get("schema") != "krewkal.hook_event/1":
        raise ApiError("invalid_params", "event is not a krewkal.hook_event/1 object")
    if event.get("event") not in EVENTS or event.get("path") not in (
        "context",
        "policy",
        "observe",
    ):
        raise ApiError("invalid_params", "unknown event or path")
    cwd = event.get("cwd")
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        raise ApiError("invalid_params", "cwd must be absolute")
    tool_event = event["event"] in ("pre_tool", "post_tool", "permission_request")
    if tool_event and (
        event.get("tool_name") not in TOOL_NAMES or not isinstance(event.get("tool_input"), dict)
    ):
        raise ApiError("invalid_params", "tool events need tool_name and tool_input")
    if event["event"] in ("pre_tool", "permission_request") and event["path"] != "policy":
        raise ApiError("invalid_params", "tool permission events use the policy path")
    return event


def _places(daemon: Daemon, workspace: str | None) -> self_protection.Places:
    return self_protection.Places(
        krewkal_home=os.path.normpath(str(daemon.home.root)),
        user_home=os.path.normpath(_state(daemon).user_home),
        workspace=workspace,
    )


def _record(  # noqa: PLR0913 - one record, keyword-only parts
    daemon: Daemon,
    record_type: str,
    *,
    run_id: str | None,
    attrs: Mapping[str, Any],
    actor: Actor = DAEMON,
    required: bool = True,
) -> None:
    """Append a record. A required record that fails refuses the call."""
    try:
        daemon.records.append(record_type, actor=actor.to_dict(), attrs=attrs, run_id=run_id)
    except Exception as exc:
        if required:
            raise ApiError("recorder_unavailable", "the record could not be written") from exc


def _person(ctx: Context) -> Actor:
    return Actor(kind="person", os_user=ctx.os_user[:64])


def _agent_actor(run: Run | None, event: Mapping[str, Any]) -> Actor:
    """The registered agent that made the call, when its session is a run member."""
    if run is not None:
        for member in run.members:
            if member.session_id == event.get("session_id") and member.tool == event.get("tool"):
                return Actor(kind="agent", agent_ref=member.agent_ref, tool=member.tool)
    return DAEMON


def _member_ref(run: Run, event: Mapping[str, Any]) -> str | None:
    actor = _agent_actor(run, event)
    return actor.agent_ref


def _policy_doc(daemon: Daemon, run: Run) -> dict[str, Any] | None:
    policy = daemon.store.approved_policy(run.workspace_root_sha256)
    return policy.doc if policy is not None else None


def _decision_attrs(
    decision: Mapping[str, Any], event: Mapping[str, Any], approval_used: str | None
) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "krewkal.decision.id": decision["decision_id"],
        "krewkal.decision.outcome": decision["outcome"],
        "krewkal.rule.ids": [str(r)[:128] for r in decision["rule_ids"][:32]],
        "krewkal.severity": decision["severity"],
        "krewkal.latency_us": int(decision["latency_us"]),
    }
    if "shadow_outcome" in decision:
        attrs["krewkal.decision.shadow_outcome"] = decision["shadow_outcome"]
    if event.get("tool_name"):
        attrs["krewkal.tool.normalized"] = str(event["tool_name"])
    raw = event.get("raw_sha256")
    if isinstance(raw, str) and raw.startswith("sha256:") and len(raw) == 71:
        attrs["krewkal.input_sha256"] = raw
    confirm = decision.get("confirm")
    if isinstance(confirm, dict):
        attrs["krewkal.approval.id"] = confirm["approval_id"]
    elif approval_used is not None:
        attrs["krewkal.approval.id"] = approval_used
    return attrs


SUMMARY_HEAD = 140
SUMMARY_TAIL = 50


def input_summary(tool_input: Any) -> str:
    """What the person sees of a call's input in the approval prompt (threat model X7).

    Compact ASCII JSON with runs of spaces folded, so padding cannot push the end of a
    command out of view. A long input keeps its start and its end and says how much is
    not shown. The approval itself stays bound to the hash of the full input.
    """
    text = json.dumps(tool_input, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    text = re.sub(" {2,}", " ", text)
    if len(text) <= SUMMARY_HEAD + SUMMARY_TAIL:
        return text
    hidden = len(text) - SUMMARY_HEAD - SUMMARY_TAIL
    return f"{text[:SUMMARY_HEAD]} ...[{hidden} characters not shown]... {text[-SUMMARY_TAIL:]}"


def _deny_instead(decision: dict[str, Any], reason: str) -> None:
    decision.update(outcome="deny", reason=reason[:600], run_effect="none")
    decision.pop("feedback", None)


def _count_call(
    daemon: Daemon, run: Run, event: Mapping[str, Any], decision: dict[str, Any]
) -> None:
    """Count a proceeding tool call against the run's caps; deny it when a cap is hit."""
    try:
        daemon.runs.check_call(run.run_id, _member_ref(run, event), "tool_call")
    except ApiError as exc:
        if exc.code == "cap_exceeded":
            _deny_instead(decision, REASON_CAP.format(cap=exc.data.get("cap", "total")))
        else:
            _deny_instead(
                decision, engine.REASON_KILLED if "killed" in exc.message else exc.message
            )


def _apply_run_effect(daemon: Daemon, run: Run, decision: Mapping[str, Any]) -> None:
    effect = decision.get("run_effect")
    if effect == "pause":
        daemon.runs.system_pause(run.run_id, StateReason.POLICY_RULE)
    elif effect == "kill":
        daemon.runs.system_kill(run.run_id, StateReason.POLICY_RULE)


def _confirm(
    daemon: Daemon, decision: dict[str, Any], event: Mapping[str, Any], run: Run, now: datetime
) -> str | None:
    """Use a granted approval for this exact call once, or open one (decision.md section 6).

    Returns the approval id when a grant was used; the decision is then proceed.
    """
    approvals = _state(daemon).approvals
    agent_ref = f"{event.get('session_id')}/{event.get('agent_id')}"
    tool_name = str(event.get("tool_name"))
    tool_input = event.get("tool_input")
    digest = request_sha256(run.run_id, agent_ref, tool_name, tool_input)
    used = approvals.consume(run.run_id, agent_ref, digest, now)
    if used is not None:
        decision.update(outcome="proceed", reason="")
        return used
    summary = input_summary(tool_input)
    approval = approvals.create(
        run_id=run.run_id,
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
    _record(
        daemon,
        "approval.requested",
        run_id=run.run_id,
        attrs={
            "krewkal.approval.id": approval.approval_id,
            "krewkal.tool.normalized": tool_name,
        },
    )
    return None


# -- hooks ------------------------------------------------------------------------------


def _sdk_run(daemon: Daemon, event: Mapping[str, Any], ctx: Context) -> Run:
    """The run an SDK adapter's ``hook.decide`` belongs to (local-api.md section 3).

    An SDK caller must send the ``agent_token`` it got from ``agent.register``, and the
    event must name the same tool and session as that membership. A revoked token (the
    run was killed or ended) raises ``token_revoked``, which the adapter turns into a deny.
    """
    if ctx.token is None:
        raise ApiError("token_invalid", "hook.decide from an SDK client needs an agent token")
    run, member = daemon.runs.authenticate(ctx.token)
    if event.get("tool") != member.tool or event.get("session_id") != member.session_id:
        raise ApiError("not_permitted", "the event is not from the token's agent")
    return run


def hook_decide(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``hook.decide``: run checks, built-in and policy rules, caps; record the decision."""
    event = validate_event(params.get("event"))
    sdk_run = _sdk_run(daemon, event, ctx) if ctx.client_kind == "sdk" else None
    now = daemon.clock.now()
    if event["path"] != "policy":
        decision, _ = engine.decide(
            engine.EngineInput(event, None, _places(daemon, None), now, no_run="proceed")
        )
        return decision
    cwd = os.path.normpath(event["cwd"])
    home = str(daemon.home.root)
    session = event.get("session_id")
    if sdk_run is not None:
        run: Run | None = sdk_run
    else:
        run = daemon.runs.run_for_hook(
            cwd, str(event.get("tool")), session if isinstance(session, str) else None
        )
    killed = kill_reason(home, cwd) is not None or (
        run is not None and kill_reason(home, run.workspace_root) is not None
    )
    view = None
    matches: tuple[Any, ...] = ()
    if run is not None:
        view = engine.RunView(run.run_id, run.state.value, run.deadline_at, run.workspace_root)
    # A trial (krewkal.roi.trial) turns every rule to shadow and also covers calls made
    # outside a run in its workspace.
    doc, trial_id = trial_policy(daemon, run, cwd, _policy_doc(daemon, run) if run else None)
    if run is not None or trial_id is not None:
        matches = tuple(evaluate_rules(doc, event))
    decision, evaluation = engine.decide(
        engine.EngineInput(
            event,
            view,
            _places(daemon, view.workspace_root if view else None),
            now,
            no_run=_state(daemon).no_run,
            kill_file_seen=killed,
            rule_matches=matches,
        )
    )
    approval_used = None
    if run is not None and run.state is RunState.ACTIVE and not killed:
        if decision["outcome"] == "confirm":
            approval_used = _confirm(daemon, decision, event, run, now)
        if decision["outcome"] == "proceed" and event["event"] in COUNTED_EVENTS:
            _count_call(daemon, run, event, decision)
        _apply_run_effect(daemon, run, decision)
        alerts = alert_rule_ids(list(evaluation.matches))
        if alerts:
            _record(
                daemon,
                "alert",
                run_id=run.run_id,
                attrs={"krewkal.rule.ids": alerts[:32], "error.type": "policy_alert"},
                required=False,
            )
    if evaluation.run_transition != "none" and run is not None:
        daemon.runs.get(run.run_id)  # latches the kill file or the deadline
    _record(
        daemon,
        "decision",
        run_id=run.run_id if run is not None else None,
        attrs={
            **_decision_attrs(decision, event, approval_used),
            **({"krewkal.trial.id": trial_id} if trial_id else {}),
        },
        actor=_agent_actor(run, event),
    )
    return decision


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


def hook_context(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``hook.context``: a short note about the run; empty when nothing applies."""
    event = validate_event(params.get("event"))
    cwd = os.path.normpath(event["cwd"])
    if kill_reason(str(daemon.home.root), cwd) is not None:
        return {"context": ""}
    lines = []
    run = daemon.runs.run_at(cwd)
    if run is not None:
        if run.state is RunState.ACTIVE:
            lines.append(
                f"KrewKal run {run.run_id} is active for task '{run.task.title}' until "
                f"{iso_ms(run.deadline_at)}. The deadline cannot be extended."
            )
        else:
            lines.append(f"KrewKal run {run.run_id} is {run.state.value}. Tool calls are blocked.")
    if event.get("tool") == "claude_code":
        sources = _disable_all_hooks_sources(cwd, _state(daemon).user_home)
        if sources:
            lines.append(
                "Warning for the person: disableAllHooks is set in "
                + ", ".join(sources)
                + ", which turns KrewKal's hooks off. Run `krewkal doctor`."
            )
    return {"context": "\n".join(lines)[:MAX_CONTEXT]}


# -- approvals ----------------------------------------------------------------------------


def approval_list(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``approval.list``."""
    run_id = params.get("run_id") if isinstance(params.get("run_id"), str) else None
    items = _state(daemon).approvals.list(daemon.clock.now(), run_id)
    return {"items": [a.to_dict() for a in items]}


def approval_grant(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``approval.grant``: presence shows the tool, the agent and an input summary."""
    approval_id = _str(params, "approval_id")
    approvals = _state(daemon).approvals
    item = approvals.get(approval_id, daemon.clock.now())
    if item is None:
        raise ApiError("invalid_params", f"no approval {approval_id}")
    if item.status != "pending":
        raise ApiError("not_permitted", f"approval {approval_id} is {item.status}")
    daemon.runs.presence.require(
        action="approve",
        target=approval_id,
        summary=(
            f"Approve one {item.tool_name} call in KrewKal run {item.run_id} "
            f"(approval {approval_id}). Input: {item.summary}"
        ),
        facts={"approval_id": approval_id, "request_sha256": item.request_sha256},
        client_kind=ctx.client_kind,
        peer_pid=ctx.peer.pid,
        run_id=item.run_id,
    )
    approvals.set_status(approval_id, "granted")
    _record(
        daemon,
        "approval.granted",
        run_id=item.run_id,
        attrs={"krewkal.approval.id": approval_id},
        actor=_person(ctx),
    )
    return {"approval_id": approval_id, "granted_at": iso_ms(daemon.clock.now())}


def approval_deny(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``approval.deny``: refusing never needs presence."""
    approval_id = _str(params, "approval_id")
    approvals = _state(daemon).approvals
    item = approvals.get(approval_id, daemon.clock.now())
    if item is None:
        raise ApiError("invalid_params", f"no approval {approval_id}")
    approvals.set_status(approval_id, "denied")
    _record(
        daemon,
        "approval.denied",
        run_id=item.run_id,
        attrs={"krewkal.approval.id": approval_id},
        actor=_person(ctx),
        required=False,
    )
    return {"approval_id": approval_id}


# -- policy -------------------------------------------------------------------------------


def _workspace(params: Mapping[str, Any]) -> Path:
    raw = _str(params, "workspace")
    path = Path(raw)
    if not path.is_absolute() or not path.is_dir():
        raise ApiError("invalid_params", "workspace must be an absolute directory path")
    return path.resolve()


def policy_status(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``policy.status``: the approved policy for a workspace and whether the file matches."""
    root = _workspace(params)
    approved = daemon.store.approved_policy(root_sha256(str(root)))
    if approved is None:
        return {"workspace": str(root), "approved": False}
    try:
        on_disk = read_policy(root).sha256
    except PolicyError:
        on_disk = None
    return {
        "workspace": str(root),
        "approved": True,
        "policy_version": approved.policy_version,
        "sha256": approved.sha256,
        "applied_at": approved.applied_at,
        "rules": rule_summary(approved.doc),
        "file_matches_approved": on_disk == approved.sha256,
        "unevaluated_kinds": unevaluated_kinds(approved.doc),
    }


def policy_apply(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``policy.apply`` (policy.md section 3): validate, check the version, presence, store."""
    root = _workspace(params)
    try:
        loaded = read_policy(root)
    except PolicyError as exc:
        raise ApiError(
            "invalid_params", "the policy file is not valid", problems=exc.problems
        ) from exc
    root_hash = root_sha256(str(root))
    current = daemon.store.approved_policy(root_hash)
    if current is not None and loaded.version <= current.policy_version:
        raise ApiError(
            "invalid_params",
            f"policy_version must be greater than {current.policy_version}, the last applied",
            problems=["policy_version not increased"],
        )
    daemon.runs.presence.require(
        action="policy_apply",
        target=root_hash,
        summary=(
            f"Apply KrewKal policy version {loaded.version} for {root} "
            f"({rule_summary(loaded.doc)} rules; {loaded.sha256[:19]})"
        ),
        facts={
            "workspace_sha256": root_hash,
            "policy_sha256": loaded.sha256,
            "policy_version": loaded.version,
            "previous_sha256": current.sha256 if current is not None else None,
        },
        client_kind=ctx.client_kind,
        peer_pid=ctx.peer.pid,
    )
    applied_at = iso_ms(daemon.clock.now())
    with daemon.store.lock:
        again = daemon.store.approved_policy(root_hash)
        if (again.sha256 if again else None) != (current.sha256 if current else None):
            raise ApiError("invalid_params", "the approved policy changed during the prompt")
        _record(
            daemon,
            "policy.applied",
            run_id=None,
            attrs={
                "krewkal.policy.sha256": loaded.sha256,
                "krewkal.policy.file_sha256": loaded.file_sha256,
                "krewkal.policy.version": loaded.version,
            },
            actor=_person(ctx),
        )
        daemon.store.set_approved_policy(
            ApprovedPolicy(
                root_sha256=root_hash,
                sha256=loaded.sha256,
                policy_version=loaded.version,
                applied_at=applied_at,
                doc=loaded.doc,
            )
        )
    return {
        "workspace": str(root),
        "policy_version": loaded.version,
        "sha256": loaded.sha256,
        "file_sha256": loaded.file_sha256,
        "applied_at": applied_at,
        "rules": rule_summary(loaded.doc),
        "unevaluated_kinds": unevaluated_kinds(loaded.doc),
    }


# -- recorder and doctor ----------------------------------------------------------------


def recorder_verify(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``recorder.verify``: the offline algorithm, run by the daemon on its own chain."""
    report = verify_local(daemon.home.root, daemon_running=True)
    return report.to_json()


def doctor_fix(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``doctor.fix``: presence first; repairs arrive with the connectors."""
    raw_tools = params.get("tools")
    tools: list[Any] = raw_tools if isinstance(raw_tools, list) else []
    daemon.runs.presence.require(
        action="doctor_fix",
        target="hooks",
        summary="Repair KrewKal hooks for the connected tools.",
        facts={"tools": [str(t)[:32] for t in tools[:16]]},
        client_kind=ctx.client_kind,
        peer_pid=ctx.peer.pid,
    )
    return {"repaired": []}


EXTRA_HANDLERS: Mapping[str, Handler] = {
    "hook.decide": hook_decide,
    "hook.context": hook_context,
    "approval.list": approval_list,
    "approval.grant": approval_grant,
    "approval.deny": approval_deny,
    "policy.status": policy_status,
    "policy.apply": policy_apply,
    "recorder.verify": recorder_verify,
    "doctor.fix": doctor_fix,
}
