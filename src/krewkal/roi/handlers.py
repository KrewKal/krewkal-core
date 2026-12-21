"""Daemon side of the ROI features: ``usage.report`` and ``trial.*`` (report.md).

Kept apart from ``krewkal.core.handlers`` so the policy work can change that file freely.
The integration points are:

- :data:`ROI_HANDLERS` and :data:`ROI_METHODS`, merged by the daemon;
- :func:`trial_policy`, called by ``hook.decide`` to get the policy to evaluate and the
  trial id to record.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from krewkal.core.errors import ApiError
from krewkal.core.ids import new_id
from krewkal.core.runs import root_sha256
from krewkal.core.seams import DAEMON, Actor
from krewkal.roi import prices, trial

if TYPE_CHECKING:
    from krewkal.board.run import Run
    from krewkal.core.daemon import Context, Daemon, Handler

USAGE_TOOLS = frozenset({"claude_code"})
MAX_MODELS = 16
TOKEN_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "cache_write_1h_tokens",
    "messages",
)
MAX_TOKENS = 2**53 - 1


def _record(
    daemon: Daemon,
    record_type: str,
    *,
    run_id: str | None,
    attrs: Mapping[str, Any],
    actor: Actor = DAEMON,
) -> dict[str, Any] | None:
    try:
        result = daemon.records.append(
            record_type, actor=actor.to_dict(), attrs=attrs, run_id=run_id
        )
    except Exception as exc:
        raise ApiError("recorder_unavailable", "the record could not be written") from exc
    return result if isinstance(result, dict) else None


def _text(params: Mapping[str, Any], key: str, limit: int) -> str:
    value = params.get(key)
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ApiError("invalid_params", f"{key} must be a short non-empty string", field=key)
    return value


def _printable(value: str) -> str:
    return "".join(ch if " " <= ch <= "~" else "?" for ch in value)


# -- usage.report ------------------------------------------------------------------------


def _model_items(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_MODELS:
        raise ApiError("invalid_params", f"models must be a list of 1 to {MAX_MODELS} items")
    items = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ApiError("invalid_params", "each model item must be an object")
        model = entry.get("model")
        tier = entry.get("tier", "base")
        if not isinstance(model, str) or not 0 < len(model) <= 128 or tier not in ("base", "long"):
            raise ApiError("invalid_params", "model must be a short string and tier base|long")
        item: dict[str, Any] = {"model": _printable(model), "tier": tier}
        for key in TOKEN_KEYS:
            value = entry.get(key, 0)
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= MAX_TOKENS
            ):
                raise ApiError("invalid_params", f"{key} must be a non-negative integer")
            item[key] = value
        items.append(item)
    return items


def usage_report(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``usage.report``: record token counts and estimated cost, numbers only.

    The shim reads the transcript and sends counts; the daemon never opens a path from a
    hook. The session's run is found as for a hook call. One ``usage.recorded`` record per
    (model, tier), holding cumulative totals for that transcript.
    """
    tool = _text(params, "tool", 32)
    if tool not in USAGE_TOOLS:
        raise ApiError("invalid_params", f"usage is not read for {tool}")
    session_id = _text(params, "session_id", 128)
    agent_id = _text(params, "agent_id", 128)
    cwd = _text(params, "cwd", 1024)
    if not cwd.startswith("/"):
        raise ApiError("invalid_params", "cwd must be absolute")
    transcript_sha = _text(params, "transcript_sha256", 71)
    if not transcript_sha.startswith("sha256:") or len(transcript_sha) != 71:
        raise ApiError("invalid_params", "transcript_sha256 must be sha256:<64 hex>")
    items = _model_items(params.get("models"))
    run = daemon.runs.run_for_hook(os.path.normpath(cwd), tool, session_id)
    actor = DAEMON
    if run is not None:
        for member in run.members:
            if member.session_id == session_id and member.tool == tool:
                actor = Actor(kind="agent", agent_ref=member.agent_ref, tool=tool)
    recorded = []
    for item in items:
        cost = prices.cost_usd_micros(
            item["model"],
            item["tier"],
            input_tokens=item["input_tokens"],
            output_tokens=item["output_tokens"],
            cache_read_tokens=item["cache_read_tokens"],
            cache_write_tokens=item["cache_write_tokens"],
            cache_write_1h_tokens=item["cache_write_1h_tokens"],
        )
        attrs: dict[str, Any] = {
            "krewkal.usage.source": "claude_code_transcript",
            "krewkal.transcript.path_sha256": transcript_sha,
            "gen_ai.conversation.id": _printable(session_id),
            "gen_ai.agent.id": _printable(agent_id),
            "gen_ai.request.model": item["model"],
            "krewkal.usage.tier": item["tier"],
            "gen_ai.usage.input_tokens": item["input_tokens"],
            "gen_ai.usage.output_tokens": item["output_tokens"],
            "krewkal.usage.cache_read_tokens": item["cache_read_tokens"],
            "krewkal.usage.cache_write_tokens": item["cache_write_tokens"],
            "krewkal.usage.cache_write_1h_tokens": item["cache_write_1h_tokens"],
            "krewkal.usage.message_count": item["messages"],
            "krewkal.cost.usd_micros": cost,
            "krewkal.cost.price_table": prices.PRICE_TABLE,
        }
        rec = _record(
            daemon,
            "usage.recorded",
            run_id=run.run_id if run is not None else None,
            attrs=attrs,
            actor=actor,
        )
        recorded.append(
            {
                "model": item["model"],
                "tier": item["tier"],
                "cost_usd_micros": cost,
                "record_id": rec.get("record_id") if rec else None,
            }
        )
    return {"run_id": run.run_id if run is not None else None, "recorded": recorded}


# -- trials ------------------------------------------------------------------------------


def _workspace(params: Mapping[str, Any]) -> Path:
    raw = _text(params, "workspace", 4096)
    path = Path(raw)
    if not path.is_absolute() or not path.is_dir():
        raise ApiError("invalid_params", "workspace must be an absolute directory path")
    return path.resolve()


def _end_expired(daemon: Daemon) -> None:
    now = daemon.clock.now()
    for item in trial.expired(trial.all_trials(daemon.store), now):
        done = trial.ended(item, now, "expired")
        _record(
            daemon,
            "trial.ended",
            run_id=None,
            attrs={
                "krewkal.trial.id": item.trial_id,
                "krewkal.workspace.sha256": item.root_sha256,
                "krewkal.trial.end_reason": "expired",
            },
        )
        trial.save(daemon.store, done)


def trial_policy(
    daemon: Daemon, run: Run | None, cwd: str, doc: dict[str, Any] | None
) -> tuple[dict[str, Any] | None, str | None]:
    """The policy to evaluate for one hook call, and the trial id if a trial covers it.

    With a run, the run's workspace decides; without one, ``cwd`` does, and the workspace's
    approved policy is used so the trial sees work done outside runs too.
    """
    trials = trial.all_trials(daemon.store)
    if not trials:
        return doc, None
    now = daemon.clock.now()
    if trial.expired(trials, now):
        _end_expired(daemon)
        trials = trial.all_trials(daemon.store)
    where = run.workspace_root if run is not None else cwd
    found = trial.covering(trials, where, now)
    if found is None:
        return doc, None
    if run is None:
        approved = daemon.store.approved_policy(found.root_sha256)
        doc = approved.doc if approved is not None else None
    return trial.shadow_doc(doc), found.trial_id


def trial_start(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``trial.start``: presence, then every rule in shadow for ``days`` days."""
    root = _workspace(params)
    days = params.get("days", trial.DEFAULT_DAYS)
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= trial.MAX_DAYS:
        raise ApiError("invalid_params", f"days must be an integer from 1 to {trial.MAX_DAYS}")
    root_hash = root_sha256(str(root))
    approved = daemon.store.approved_policy(root_hash)
    if approved is None:
        raise ApiError("policy_unapproved", "apply a policy here before starting a trial")
    _end_expired(daemon)
    now = daemon.clock.now()
    current = trial.load(daemon.store, root_hash)
    if current is not None and current.active(now):
        raise ApiError("invalid_params", f"trial {current.trial_id} is already running here")
    daemon.runs.presence.require(
        action="policy_apply",
        target=root_hash,
        summary=(
            f"Start a KrewKal trial for {root}: for {days} days every rule is recorded but "
            "does not block (shadow mode). Caps, deadlines, kill and self-protection stay on."
        ),
        facts={
            "workspace_sha256": root_hash,
            "trial_days": days,
            "policy_sha256": approved.sha256,
        },
        client_kind=ctx.client_kind,
        peer_pid=ctx.peer.pid,
    )
    item = trial.new_trial(
        trial_id=new_id("trl", now),
        workspace_root=str(root),
        root_sha256=root_hash,
        now=now,
        days=days,
        policy_sha256=approved.sha256,
        policy_version=approved.policy_version,
    )
    _record(
        daemon,
        "trial.started",
        run_id=None,
        attrs={
            "krewkal.trial.id": item.trial_id,
            "krewkal.trial.days": days,
            "krewkal.trial.ends_at": item.ends_at,
            "krewkal.workspace.sha256": root_hash,
            "krewkal.policy.sha256": approved.sha256,
            "krewkal.policy.version": approved.policy_version,
        },
        actor=Actor(kind="person", os_user=ctx.os_user[:64]),
    )
    trial.save(daemon.store, item)
    return item.to_json()


def trial_status(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``trial.status``: the latest trial for a workspace, and the approved policy."""
    root = _workspace(params)
    _end_expired(daemon)
    root_hash = root_sha256(str(root))
    item = trial.load(daemon.store, root_hash)
    approved = daemon.store.approved_policy(root_hash)
    return {
        "workspace": str(root),
        "trial": item.to_json() if item is not None else None,
        "policy": approved.doc if approved is not None else None,
        "policy_version": approved.policy_version if approved is not None else None,
    }


def trial_end(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``trial.end``: stop a trial now. Raises protection, so no presence."""
    root = _workspace(params)
    reason = params.get("reason", "person_end")
    if reason not in ("person_end", "enforced"):
        raise ApiError("invalid_params", "reason must be person_end or enforced")
    root_hash = root_sha256(str(root))
    item = trial.load(daemon.store, root_hash)
    now = daemon.clock.now()
    if item is None or not item.active(now):
        raise ApiError("invalid_params", "no trial is running here")
    attrs: dict[str, Any] = {
        "krewkal.trial.id": item.trial_id,
        "krewkal.workspace.sha256": root_hash,
        "krewkal.trial.end_reason": reason,
    }
    rules = params.get("rules_enforced")
    if isinstance(rules, list):
        attrs["krewkal.trial.rules_enforced"] = [_printable(str(r))[:128] for r in rules[:32]]
    _record(
        daemon,
        "trial.ended",
        run_id=None,
        attrs=attrs,
        actor=Actor(kind="person", os_user=ctx.os_user[:64]),
    )
    done = trial.ended(item, now, reason)
    trial.save(daemon.store, done)
    return done.to_json()


ROI_HANDLERS: Mapping[str, Handler] = {
    "usage.report": usage_report,
    "trial.start": trial_start,
    "trial.status": trial_status,
    "trial.end": trial_end,
}
#: (method, allowed client kinds) for the daemon's METHODS table (local-api.md).
ROI_METHODS: tuple[tuple[str, str], ...] = (
    ("usage.report", "shim"),
    ("trial.start", "cli"),
    ("trial.status", "cli,console"),
    ("trial.end", "cli,console"),
)
