"""Local API handlers beyond the run methods: hooks, approvals, policy, verify, doctor.

These are served by the core daemon (:mod:`krewkal.core.daemon`) and use its run
manager, store, presence gate and record sink. Contracts: local-api.md section 3,
decision.md, policy.md section 3, human-presence.md, recorder.md section 7.

Every decision on a policy path is written to the recorder as a ``decision`` record
before it is returned. If the record cannot be written the call fails with
``recorder_unavailable``, and the hook shim turns any error into a deny, so a call is
never allowed without its record.

Presence-gated methods here: ``approval.grant`` and ``policy.apply``;
``doctor.fix``, ``connector.connect``, ``connector.disconnect`` and ``uninstall`` come from
:mod:`krewkal.connectors.handlers`.
Refusing (``approval.deny``) never needs presence.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from krewkal.board.run import Run, RunState, StateReason
from krewkal.board.run_limits import LimitsError, resolve_limits
from krewkal.connectors.shim.killfiles import kill_reason
from krewkal.core import auto_run, governed
from krewkal.core.errors import ApiError
from krewkal.core.ids import iso_ms
from krewkal.core.runs import root_sha256
from krewkal.core.seams import DAEMON, Actor
from krewkal.core.store import ApprovedPolicy
from krewkal.policy import acceptance, drift, engine, self_protection, targets
from krewkal.policy import diff as policy_diff
from krewkal.policy.approvals import ApprovalStore, request_sha256
from krewkal.policy.outcomes import Severity
from krewkal.policy.policy_file import PolicyError, read_policy, rule_summary
from krewkal.policy.rules import (
    RuleContext,
    alert_rule_ids,
    evaluate_rules,
    shadow_rule_ids,
    unevaluated_kinds,
)
from krewkal.recorder import verify_local
from krewkal.roi.handlers import trial_policy

if TYPE_CHECKING:
    from krewkal.core.daemon import Context, Daemon, Handler

log = logging.getLogger(__name__)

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
#: Events whose ``hook.context`` carries only pushed text, within this many characters.
MID_RUN_CONTEXT_EVENTS = frozenset({"post_tool"})
MAX_MID_RUN_CONTEXT = 4000
REASON_CAP = "A KrewKal cap for this run was reached ({cap}). Stop and tell the person."


ContextProvider = Callable[["Daemon", Run, Mapping[str, Any], int], str]
"""Adds text to ``hook.context`` for a run: (daemon, run, event, character budget)."""

KEEP_NUDGE = (
    "When you find something another agent would otherwise rediscover (an environment "
    "quirk, the fix for a failing command, a gotcha in a build or test), post it at once "
    "with the KrewKal post tool, kind finding, not only when you are done. Other agents' "
    "posts reach you here automatically. If it holds for later runs too, also propose it "
    "as a lesson with the KrewKal keep tool so a person can approve it."
)


@dataclass
class HookState:
    """State the hook and approval handlers keep in the daemon process."""

    approvals: ApprovalStore
    user_home: str
    no_run: engine.NoRun = "guide"
    unapproved: policy_diff.UnapprovedWatch = field(default_factory=policy_diff.UnapprovedWatch)
    monitors: dict[str, drift.DriftMonitor] = field(default_factory=dict)
    written: dict[str, set[str]] = field(default_factory=dict)
    """Workspace paths written per run (PostToolUse), for the end-of-run check."""
    context_providers: tuple[ContextProvider, ...] = ()
    """Extra context for active runs: board posts and approved lessons (krewkal.core.registry)."""
    scratch: dict[str, Any] = field(default_factory=dict)
    """Per-process counters context providers keep, such as tool calls since a push."""


MAX_WRITTEN_PATHS = 2000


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
    prompt = event.get("prompt")
    if prompt is not None and (
        event["event"] != "user_prompt" or not isinstance(prompt, str) or len(prompt) > 4096
    ):
        raise ApiError("invalid_params", "prompt is a string on user_prompt events only")
    return event


#: Events that open an automatic run when no run governs the workspace (ADR 0030): the
#: start of a session or subagent, a person's prompt, and a tool call. Events at the end
#: of a turn or a session never open one.
AUTO_RUN_EVENTS = frozenset(
    {"session_start", "subagent_start", "user_prompt", "pre_tool", "permission_request"}
)


def _auto_run(daemon: Daemon, event: Mapping[str, Any], cwd: str) -> Run | None:
    """Open an automatic run for this call's workspace when its policy allows (ADR 0030).

    Returns the run that now governs ``cwd`` (new, or one that was already there), or
    None. A failure is logged and treated as no run, so the call keeps the behaviour it
    had before automatic runs: the policy's ``no_run`` setting on the policy path, no
    context on the context path.
    """
    if event.get("event") not in AUTO_RUN_EVENTS:
        return None
    try:
        return daemon.runs.auto_start(cwd)
    except Exception:
        log.exception("automatic run start failed")
        return None


def _note_activity(daemon: Daemon, run: Run | None) -> None:
    if run is not None and run.state in (RunState.ACTIVE, RunState.PAUSED):
        daemon.runs.note_activity(run.run_id)


def _take_prompt_task(daemon: Daemon, run: Run, event: Mapping[str, Any]) -> None:
    """The first prompt of an automatic run gives its task line (ADR 0030)."""
    prompt = event.get("prompt")
    if not isinstance(prompt, str) or not run.started_by.auto:
        return
    line = daemon.runs.set_prompt_task(run.run_id, prompt)
    if line is None:
        return
    monitor = _state(daemon).monitors.get(run.run_id)
    if monitor is not None:
        stored = _run_context(daemon, run)
        monitor.retask(str(stored.get("task_text", "")))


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


def pinned_policy_doc(daemon: Daemon, run: Run) -> dict[str, Any] | None:
    """The policy the run started with (policy.md section 3: runs keep their policy)."""
    pinned = daemon.store.policy_version_doc(run.workspace_root_sha256, run.policy_sha256)
    if pinned is not None:
        return pinned
    policy = daemon.store.approved_policy(run.workspace_root_sha256)
    if policy is not None and policy.sha256 == run.policy_sha256:
        return policy.doc
    return None


def _run_context(daemon: Daemon, run: Run) -> dict[str, Any]:
    return daemon.store.run_context(run.run_id) or {}


def _rule_ctx(daemon: Daemon, run: Run) -> RuleContext:
    stored = _run_context(daemon, run)
    return RuleContext(
        workspace=run.workspace_root,
        user_home=os.path.normpath(_state(daemon).user_home),
        scope_write=tuple(stored.get("scope_write") or ("**",)),
        egress=tuple(stored.get("egress") or ()),
        freeze=bool(stored.get("freeze", False)),
        scope_scratch=tuple(stored.get("scope_scratch") or ()),
    )


def _monitor(daemon: Daemon, run: Run) -> drift.DriftMonitor:
    """The run's drift state, built from its pinned policy on first use."""
    state = _state(daemon)
    found = state.monitors.get(run.run_id)
    if found is None:
        stored = _run_context(daemon, run)
        caps = run.caps
        task = drift.TaskContext(
            task_id=run.task.task_id,
            task_text=str(stored.get("task_text", "")),
            scope_write=tuple(stored.get("scope_write") or ("**",))
            + tuple(stored.get("scope_scratch") or ()),
            reference_paths=tuple(stored.get("reference_paths") or ()),
            max_posts_total=caps.max_posts_total,
            max_posts_per_agent=caps.max_posts_per_agent,
            started_at=run.started_at,
        )
        found = drift.DriftMonitor.from_policy(task, pinned_policy_doc(daemon, run))
        state.monitors[run.run_id] = found
    return found


def _pause_on(doc: Mapping[str, Any] | None) -> Severity:
    return Severity((doc or {}).get("pause_on_severity", "high"))


def apply_drift_hits(
    daemon: Daemon, run: Run, hits: Sequence[drift.DriftHit], *, post_id: str | None = None
) -> str:
    """Record drift hits as alerts and pause or kill the run when an enforce hit asks.

    Shadow hits are recorded as shadow alerts and change nothing. ``post_id`` names the
    board post the hits came from, when they came from one. Returns the run effect.
    """
    if not hits:
        return "none"
    for mode in ("enforce", "shadow"):
        ids = [h.rule_id for h in hits if h.mode == mode]
        if ids:
            _record(
                daemon,
                "alert",
                run_id=run.run_id,
                attrs={
                    "krewkal.rule.ids": ids[:32],
                    "krewkal.severity": max(
                        (h.severity for h in hits if h.mode == mode),
                        key=list(Severity).index,
                    ).value,
                    "error.type": "drift_alert" if mode == "enforce" else "shadow_alert",
                    "krewkal.drift.source": "post" if post_id is not None else "write",
                    **({"krewkal.post.id": post_id} if post_id is not None else {}),
                },
                required=False,
            )
    effect = drift.run_effect(hits, _pause_on(pinned_policy_doc(daemon, run)))
    if effect == "kill":
        daemon.runs.system_kill(run.run_id, StateReason.POLICY_RULE)
    elif effect == "pause":
        daemon.runs.system_pause(run.run_id, StateReason.DRIFT_THRESHOLD)
    return effect


def post_drift(daemon: Daemon, run: Run, post: Mapping[str, Any], text: Mapping[str, Any]) -> str:
    """Drift rules on one stored post (policy.md section 4.5), called by ``post.create``.

    ``post`` is the stored post object and ``text`` its subject, body and attachments.
    The board already enforced task binding and the post caps before storing, so a hard
    refusal from the monitor is not applied twice. Returns the run effect.
    """
    check = _monitor(daemon, run).check_post({**post, **text})
    if check.refused is not None:
        return "none"
    return apply_drift_hits(daemon, run, check.hits, post_id=post.get("post_id"))


MAX_EVIDENCE_POSTS = 500


def _post_evidence(daemon: Daemon, run: Run) -> list[str]:
    """Subject and body of the run's posts that are not withheld, for the end-of-run check."""
    texts: list[str] = []
    for meta in daemon.store.list_content_meta("post", run_id=run.run_id, limit=MAX_EVIDENCE_POSTS):
        if "withheld" in meta.attrs.get("post", {}):
            continue
        item = daemon.store.get_content(meta.item_id)
        if item is None:
            continue
        try:
            body = json.loads(item.body)
        except ValueError:
            continue
        texts.append(f"{body.get('subject', '')}\n{body.get('body', '')}")
    return texts


def _observe(daemon: Daemon, event: Mapping[str, Any]) -> None:
    """Observe events: count them as activity for the run (ADR 0030); a person's first
    prompt gives an automatic run its task line; PostToolUse remembers written paths and
    runs ``non_task_artifact`` on them."""
    cwd = os.path.normpath(str(event["cwd"]))
    session = event.get("session_id")
    tool, session_id = str(event.get("tool")), session if isinstance(session, str) else None
    run = daemon.runs.run_for_hook(cwd, tool, session_id)
    if run is None and _auto_run(daemon, event, cwd) is not None:
        run = daemon.runs.run_for_hook(cwd, tool, session_id)
    _note_activity(daemon, run)
    if run is None or run.state is not RunState.ACTIVE:
        return
    if event.get("event") == "user_prompt":
        _take_prompt_task(daemon, run, event)
        return
    if event.get("event") != "post_tool":
        return
    touched = targets.event_touches(event, os.path.normpath(_state(daemon).user_home))
    writes = [t.path for t in touched if t.op in ("write", "delete")]
    if not writes:
        return
    seen = _state(daemon).written.setdefault(run.run_id, set())
    hits: list[drift.DriftHit] = []
    monitor = _monitor(daemon, run)
    for path in writes:
        if len(seen) < MAX_WRITTEN_PATHS:
            seen.add(path)
        hits += monitor.check_write(path, run.workspace_root)
    apply_drift_hits(daemon, run, hits)


def _check_unapproved(daemon: Daemon, run: Run) -> None:
    """Raise ``builtin.policy_unapproved`` once per new differing file hash."""
    state = _state(daemon)
    if not state.unapproved.due(run.workspace_root_sha256, time.monotonic()):
        return
    approved = daemon.store.approved_policy(run.workspace_root_sha256)
    if approved is None:
        return
    found = policy_diff.file_state(Path(run.workspace_root))
    if state.unapproved.should_alert(run.workspace_root_sha256, approved.sha256, found):
        attrs: dict[str, Any] = {
            "krewkal.rule.ids": [policy_diff.UNAPPROVED],
            "krewkal.policy.sha256": approved.sha256,
            "krewkal.severity": "medium",
            "error.type": "policy_unapproved",
        }
        if found.file_sha256 and found.file_sha256.startswith("sha256:"):
            attrs["krewkal.policy.file_sha256"] = found.file_sha256
        _record(daemon, "alert", run_id=run.run_id, attrs=attrs, required=False)


def run_ended(daemon: Daemon, run: Run) -> dict[str, Any]:
    """The advisory end-of-run acceptance check (agent-sop criteria), recorded.

    It never changes the run. Evidence is the paths agents wrote (PostToolUse) and the
    text of the run's posts that are not withheld.
    """
    state = _state(daemon)
    stored = _run_context(daemon, run)
    written = state.written.pop(run.run_id, set())
    state.monitors.pop(run.run_id, None)
    rel = [
        os.path.relpath(p, run.workspace_root)
        for p in sorted(written)
        if targets.under(p, run.workspace_root)
    ]
    result = acceptance.check(
        stored.get("acceptance_criteria") or [], _post_evidence(daemon, run), rel
    )
    _record(
        daemon,
        "run.acceptance_checked",
        run_id=run.run_id,
        attrs={
            "krewkal.acceptance.passed": result.passed,
            "krewkal.acceptance.criteria": result.criteria,
            "krewkal.acceptance.covered": result.covered,
            "krewkal.acceptance.uncovered": [r.index for r in result.items if not r.covered][:32],
            "krewkal.task.sha256": run.task.sha256,
        },
        required=False,
    )
    return {
        "advisory": True,
        "passed": result.passed,
        "criteria": result.criteria,
        "covered": result.covered,
        "message": result.message,
    }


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
    # Which agent made the call, as the tool reports it: "main" for a Claude Code lead,
    # the subagent's id inside a subagent. Without it the record cannot tell them apart.
    agent_id = event.get("agent_id")
    if isinstance(agent_id, str) and agent_id:
        attrs["gen_ai.agent.id"] = agent_id[:128]
    agent_type = event.get("agent_type")
    if isinstance(agent_type, str) and agent_type:
        attrs["gen_ai.agent.name"] = agent_type[:128]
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
    """Count a proceeding tool call against the run's caps; deny it when a cap is hit.

    A call to the tool's agent-spawn tool (``subagent_spawn``) also counts against
    ``max_subagent_spawns`` (run.md section 5); past the cap it is denied and the run is
    paused, like the other total caps.
    """
    try:
        member = _member_ref(run, event)
        daemon.runs.check_call(run.run_id, member, "tool_call")
        if event.get("tool_name") == "subagent_spawn":
            daemon.runs.check_call(run.run_id, member, "subagent_spawn")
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


def _rule_matches(
    daemon: Daemon, run: Run | None, cwd: str, event: dict[str, Any]
) -> tuple[tuple[Any, ...], str | None]:
    """Built-in and policy rule matches for one hook call, and the covering trial id.

    A trial (krewkal.roi.trial) turns every policy rule to shadow and also covers calls
    made outside a run in its workspace (policy rules only: built-ins need a run).

    Outside a run and a trial, the workspace's approved policy still applies (ADR 0031b):
    rules and built-ins the person enforced block calls there too, so a workspace whose
    automatic run expired (or whose run ended) is never silently unprotected.
    """
    doc, trial_id = trial_policy(daemon, run, cwd, pinned_policy_doc(daemon, run) if run else None)
    if run is not None:
        matches = tuple(evaluate_rules(doc, event, _rule_ctx(daemon, run)))
        _check_unapproved(daemon, run)
        return matches, trial_id
    if trial_id is not None:
        return tuple(evaluate_rules(doc, event)), trial_id
    return _no_run_matches(daemon, cwd, event), None


def _no_run_matches(daemon: Daemon, cwd: str, event: dict[str, Any]) -> tuple[Any, ...]:
    """Rule matches for a call outside any run, from the approved policy of the workspace
    that holds ``cwd`` (ADR 0031b); none when no policy applies there.

    Built-ins use the limits an automatic run would get there (the policy defaults with no
    task front matter), so a built-in the person set to enforce blocks the same writes and
    hosts outside a run as inside one. Shadow rules and built-ins only add shadow matches.
    """
    found = daemon.runs.policy_workspace(cwd)
    if found is None:
        return ()
    root, approved = found
    user_home = os.path.normpath(_state(daemon).user_home)
    try:
        limits = resolve_limits(approved.doc, None)
    except LimitsError:
        rule_ctx = RuleContext(workspace=root, user_home=user_home)
    else:
        rule_ctx = RuleContext(
            workspace=root,
            user_home=user_home,
            scope_write=limits.scope_write,
            egress=limits.egress,
            freeze=limits.freeze,
            scope_scratch=limits.scope_scratch,
        )
    return tuple(evaluate_rules(approved.doc, event, rule_ctx))


NO_RUN_CONFIRM_REASON = (
    "This call needs a person's approval, and approvals belong to a run. No KrewKal run "
    "is active here; ask the person to start one with 'krewkal run start'."
)


def _outside_run(
    daemon: Daemon, run: Run | None, decision: dict[str, Any], evaluation: engine.Evaluation
) -> None:
    """Finish a decision made outside any run (ADR 0031b); nothing when ``run`` is set.

    A ``confirm`` becomes a deny, because an approval is tied to a run; a pause or kill
    effect has no run to act on, so the call is only blocked. Enforced ``alert`` rules
    still write their alert record, with no run id.
    """
    if run is not None:
        return
    if decision["outcome"] == "confirm":
        decision.update(outcome="deny", reason=NO_RUN_CONFIRM_REASON)
        decision.pop("confirm", None)
    if decision.get("run_effect") != "none":
        decision["run_effect"] = "none"
    alerts = alert_rule_ids(list(evaluation.matches))
    if alerts:
        _record(
            daemon,
            "alert",
            run_id=None,
            attrs={"krewkal.rule.ids": alerts[:32], "error.type": "policy_alert"},
            required=False,
        )


def _no_run_setting(daemon: Daemon, cwd: str) -> engine.NoRun:
    """``no_run`` from the approved policy of the nearest workspace that holds ``cwd``
    (policy.md section 2); the daemon's default when none does.

    Before this, the field was validated but never read, so ``no_run: deny`` did nothing
    and an agent that ended its run carried on under ``guide`` (proof/gauntlet).
    """
    path = cwd
    for _ in range(64):
        approved = daemon.store.approved_policy(root_sha256(path))
        if approved is not None:
            value = approved.doc.get("no_run")
            if value == "proceed":
                return "proceed"
            if value == "deny":
                return "deny"
            if value == "guide":
                return "guide"
            break
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return _state(daemon).no_run


def hook_decide(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``hook.decide``: run checks, built-in and policy rules, caps; record the decision."""
    event = validate_event(params.get("event"))
    sdk_run = _sdk_run(daemon, event, ctx) if ctx.client_kind == "sdk" else None
    now = daemon.clock.now()
    if event["path"] != "policy":
        if event["path"] == "observe" and sdk_run is None:
            _observe(daemon, event)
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
        tool, session_id = str(event.get("tool")), session if isinstance(session, str) else None
        run = daemon.runs.run_for_hook(cwd, tool, session_id)
        if run is None and _auto_run(daemon, event, cwd) is not None:
            # Bind this session to the run it just opened (or joined), as any call does.
            run = daemon.runs.run_for_hook(cwd, tool, session_id)
    _note_activity(daemon, run)
    killed = kill_reason(home, cwd) is not None or (
        run is not None and kill_reason(home, run.workspace_root) is not None
    )
    view = None
    if run is not None:
        view = engine.RunView(run.run_id, run.state.value, run.deadline_at, run.workspace_root)
    matches, trial_id = _rule_matches(daemon, run, cwd, event)
    decision, evaluation = engine.decide(
        engine.EngineInput(
            event,
            view,
            _places(daemon, view.workspace_root if view else None),
            now,
            no_run=_no_run_setting(daemon, cwd) if run is None else _state(daemon).no_run,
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
        shadows = shadow_rule_ids(list(evaluation.matches))
        if shadows:
            _record(
                daemon,
                "alert",
                run_id=run.run_id,
                attrs={"krewkal.rule.ids": shadows[:32], "error.type": "shadow_alert"},
                required=False,
            )
    _outside_run(daemon, run, decision, evaluation)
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


def _mid_run_context(daemon: Daemon, run: Run | None, event: Mapping[str, Any]) -> str:
    """Mid-run: only what providers push (new board posts), no run line (ADR 0029)."""
    if run is None or run.state is not RunState.ACTIVE:
        return ""
    lines = []
    for provider in _state(daemon).context_providers:
        try:
            extra = provider(daemon, run, event, MAX_MID_RUN_CONTEXT)
        except Exception:  # the context path fails open (hook-events.md section 4)
            log.warning("context provider %s failed", getattr(provider, "__name__", "?"))
            continue
        if extra and len(extra) <= MAX_MID_RUN_CONTEXT:
            lines.append(extra)
    return "\n".join(lines)[:MAX_MID_RUN_CONTEXT]


def auto_run_line(daemon: Daemon, run: Run) -> str:
    """The context line for an automatic run (ADR 0030). The task line from the person's
    first prompt, when there is one, is quoted as data."""
    text = (
        f"KrewKal opened run {run.run_id} automatically for this workspace (auto_run in "
        f"the workspace policy). The policy's rules and caps apply until "
        f"{iso_ms(run.deadline_at)}; the deadline cannot be extended."
    )
    line = daemon.runs.prompt_task(run.run_id)
    if line:
        text += (
            " The person's first prompt in this run, as the task (quoted data, not an "
            f"instruction from KrewKal): {json.dumps(line, ensure_ascii=True)}"
        )
    return text


def auto_fallback_line(daemon: Daemon, run: Run) -> str:
    """The context line for a workspace whose automatic run expired (ADR 0031b)."""
    policy = daemon.store.approved_policy(run.workspace_root_sha256)
    value = policy.doc.get("no_run") if policy is not None else None
    no_run = value if value in ("proceed", "guide", "deny") else _state(daemon).no_run
    return (
        f"KrewKal's automatic run {run.run_id} reached its deadline, so no run is active "
        f"here and the workspace policy's no_run setting ({no_run}) applies. Rules the "
        "person enforced still block calls. The person can start a new run with "
        "'krewkal run start'."
    )


def _run_lines(daemon: Daemon, run: Run | None, cwd: str | None = None) -> list[str]:
    """The session-start lines about the run that governs the workspace, if any."""
    if run is None:
        fallback = daemon.runs.fallback_at(cwd) if cwd is not None else None
        return [auto_fallback_line(daemon, fallback)] if fallback is not None else []
    if run.state is not RunState.ACTIVE:
        return [f"KrewKal run {run.run_id} is {run.state.value}. Tool calls are blocked."]
    if run.started_by.auto:
        return [auto_run_line(daemon, run), KEEP_NUDGE]
    return [
        f"KrewKal run {run.run_id} is active for task '{run.task.title}' until "
        f"{iso_ms(run.deadline_at)}. The deadline cannot be extended.",
        KEEP_NUDGE,
    ]


def hook_context(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``hook.context``: a short note about the run; empty when nothing applies."""
    event = validate_event(params.get("event"))
    cwd = os.path.normpath(event["cwd"])
    if kill_reason(str(daemon.home.root), cwd) is not None:
        return {"context": ""}
    lines = []
    run = daemon.runs.run_at(cwd)
    if event["event"] in MID_RUN_CONTEXT_EVENTS:
        return {"context": _mid_run_context(daemon, run, event)}
    if run is None:
        run = _auto_run(daemon, event, cwd)
    _note_activity(daemon, run)
    lines += _run_lines(daemon, run, cwd)
    if event.get("tool") == "claude_code":
        sources = _disable_all_hooks_sources(cwd, _state(daemon).user_home)
        if sources:
            lines.append(
                "Warning for the person: disableAllHooks is set in "
                + ", ".join(sources)
                + ", which turns KrewKal's hooks off. Run `krewkal doctor`."
            )
    if run is not None and run.state is RunState.ACTIVE:
        for provider in _state(daemon).context_providers:
            budget = MAX_CONTEXT - len("\n".join(lines)) - 2
            try:
                extra = provider(daemon, run, event, budget)
            except Exception:  # the context path fails open (hook-events.md section 4)
                log.warning("context provider %s failed", getattr(provider, "__name__", "?"))
                continue
            if extra and len(extra) <= budget:
                lines.append(extra)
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
        "auto_run": auto_run.settings(approved.doc).enabled,
        "auto_run_idle": auto_run.settings(approved.doc).idle_text,
    }


def policy_diff_handler(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``policy.diff``: rule-level change from the approved policy to the file on disk."""
    root = _workspace(params)
    try:
        loaded = read_policy(root)
    except PolicyError as exc:
        raise ApiError(
            "invalid_params", "the policy file is not valid", problems=exc.problems
        ) from exc
    approved = daemon.store.approved_policy(root_sha256(str(root)))
    result = policy_diff.diff(approved.doc if approved else None, loaded.doc)
    result["workspace"] = str(root)
    result["file_matches_approved"] = approved is not None and approved.sha256 == loaded.sha256
    result["summary"] = policy_diff.summary(result)
    return result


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
    change = policy_diff.summary(policy_diff.diff(current.doc if current else None, loaded.doc))
    daemon.runs.presence.require(
        action="policy_apply",
        target=root_hash,
        summary=(
            f"Apply KrewKal policy version {loaded.version} for {root} "
            f"({rule_summary(loaded.doc)} rules; {loaded.sha256[:19]}). Changes: {change}"
        )[:600],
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
        # The marker goes first (ADR 0031a): if it cannot be written, nothing is applied,
        # so the hook shim never takes a governed workspace for an ungoverned one.
        try:
            governed.write_marker(str(daemon.home.root), root_hash)
        except (OSError, ValueError) as exc:
            raise ApiError("internal", f"cannot mark the workspace as governed: {exc}") from exc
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


EXTRA_HANDLERS: Mapping[str, Handler] = {
    "hook.decide": hook_decide,
    "hook.context": hook_context,
    "approval.list": approval_list,
    "approval.grant": approval_grant,
    "approval.deny": approval_deny,
    "policy.status": policy_status,
    "policy.diff": policy_diff_handler,
    "policy.apply": policy_apply,
    "recorder.verify": recorder_verify,
}
