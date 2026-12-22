"""The decision engine, first slice (decision.md, run.md section 3, ADR 0004).

A pure function of (event, run view, protected places, clock value). It does no I/O, so
the same inputs always give the same decision and recorded inputs can be replayed.

This slice implements:

1. Run checks (run.md section 3, steps 3 to 5): no run uses the ``no_run`` setting
   (default: proceed with a note); a paused, killed or expired run, or a passed deadline,
   denies every policy event. A kill file seen by the daemon denies as killed.
2. ``builtin.self_protection`` and ``builtin.team_inbox_write`` (always enforce).
3. Composition (most restrictive wins, shadow kept apart) for the rules above.

Policy file rules, caps and Confirm-producing rules come in later slices. The engine never
returns ``transform`` for a hook event, and adapters never render ``proceed`` as a tool
"allow" that would skip the tool's own permission prompt (threat model X10).
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from krewkal.core.ids import new_id
from krewkal.policy import self_protection
from krewkal.policy.outcomes import (
    Action,
    Composed,
    Deny,
    Match,
    Outcome,
    Proceed,
    Severity,
    compose,
)

NoRun = Literal["proceed", "guide", "deny"]
TOOL_EVENTS = frozenset({"pre_tool", "permission_request"})

REASON_PAUSED = "This KrewKal run is paused. Stop and wait for the person to resume it."
REASON_KILLED = "This KrewKal run was stopped. Do not continue; tell the person you stopped."
REASON_EXPIRED = (
    "This KrewKal run reached its deadline. Do not continue; the person can start a new run."
)
REASON_ENDED = "This KrewKal run has ended."
REASON_NO_RUN = (
    "No KrewKal run is active in this workspace, so this call is blocked by policy. Ask the "
    "person to start a run."
)


@dataclass(frozen=True)
class RunView:
    """The parts of a run the engine needs."""

    run_id: str
    state: str
    deadline_at: datetime
    workspace_root: str


@dataclass(frozen=True)
class EngineInput:
    """Everything one decision depends on."""

    event: Mapping[str, Any]
    run: RunView | None
    places: self_protection.Places
    now: datetime
    no_run: NoRun = "guide"
    kill_file_seen: bool = False
    rule_matches: tuple[Match, ...] = ()
    """Matches from policy-file rules, evaluated by later slices and composed here."""


@dataclass(frozen=True)
class Evaluation:
    """The engine's answer before it is written as a decision."""

    composed: Composed
    run_transition: Literal["none", "killed", "expired"] = "none"
    note: str = ""
    matches: tuple[Match, ...] = field(default=())


def _deny(reason: str) -> Composed:
    return Composed(Deny(reason), None, (), Severity.NONE, "")


def evaluate(inp: EngineInput) -> Evaluation:  # noqa: PLR0911
    """Decide one normalized event."""
    run = inp.run
    if inp.kill_file_seen:
        return Evaluation(_deny(REASON_KILLED), run_transition="killed" if run else "none")
    if run is None:
        if inp.no_run == "deny":
            return Evaluation(_deny(REASON_NO_RUN))
        note = "No KrewKal run is active here." if inp.no_run == "guide" else ""
        composed = _rules(inp)
        return Evaluation(composed.composed, note=note, matches=composed.matches)
    if run.state == "paused":
        if inp.now >= run.deadline_at:
            return Evaluation(_deny(REASON_EXPIRED), run_transition="expired")
        return Evaluation(_deny(REASON_PAUSED))
    if run.state == "killed":
        return Evaluation(_deny(REASON_KILLED))
    if run.state == "expired":
        return Evaluation(_deny(REASON_EXPIRED))
    if run.state == "ended":
        return Evaluation(_deny(REASON_ENDED))
    if run.state != "active":
        return Evaluation(_deny(f"This KrewKal run is {run.state}."))
    if inp.now >= run.deadline_at:
        return Evaluation(_deny(REASON_EXPIRED), run_transition="expired")
    return _rules(inp)


def _rules(inp: EngineInput) -> Evaluation:
    event = inp.event
    matches: list[Match] = []
    if event.get("event") in TOOL_EVENTS:
        tool_input = event.get("tool_input")
        hit = self_protection.check(
            str(event.get("tool_name", "other")),
            tool_input if isinstance(tool_input, Mapping) else {},
            str(event.get("cwd", "/")),
            inp.places,
        )
        if hit is not None:
            rule_id, _detail = hit
            if rule_id != self_protection.SELF_PROTECTION:
                reason = self_protection.INBOX_REASON
            elif event.get("tool_name") == "shell":
                reason = self_protection.SHELL_REASON
            else:
                reason = self_protection.REASON
            action: Action = Deny(reason)
            matches.append(Match(rule_id, action, Severity.HIGH, "enforce"))
    matches.extend(inp.rule_matches)
    return Evaluation(compose(matches), matches=tuple(matches))


def to_decision(
    evaluation: Evaluation, *, now: datetime, started_ns: int | None = None
) -> dict[str, Any]:
    """Write an evaluation as a ``krewkal.decision/1`` object."""
    composed = evaluation.composed
    action = composed.action
    outcome = action.outcome
    if outcome is Outcome.TRANSFORM:  # never on hooks at P0 (decision.md section 4)
        action = Deny("KrewKal could not apply a required change to this call.")
        outcome = Outcome.DENY
    reason = "" if isinstance(action, Proceed) else str(getattr(action, "reason", ""))
    decision: dict[str, Any] = {
        "schema": "krewkal.decision/1",
        "decision_id": new_id("dec", now),
        "outcome": outcome.value,
        "reason": reason[:600],
        "rule_ids": list(composed.rule_ids)[:64],
        "severity": composed.severity.value,
        "run_effect": action.run_effect if isinstance(action, Deny) else "none",
        "engine_error": False,
        "latency_us": 0,
    }
    if composed.shadow is not None:
        decision["shadow_outcome"] = composed.shadow.outcome.value
    if outcome is Outcome.GUIDE:
        decision["feedback"] = composed.feedback[:1200]
    if started_ns is not None:
        decision["latency_us"] = max(0, (time.perf_counter_ns() - started_ns) // 1000)
    return decision


def error_decision(reason: str, *, now: datetime) -> dict[str, Any]:
    """The ``on_error: deny`` decision for policy paths."""
    return {
        "schema": "krewkal.decision/1",
        "decision_id": new_id("dec", now),
        "outcome": "deny",
        "reason": reason[:600],
        "rule_ids": [],
        "severity": "none",
        "run_effect": "none",
        "engine_error": True,
        "latency_us": 0,
    }


def decide(inp: EngineInput) -> tuple[dict[str, Any], Evaluation]:
    """Evaluate and write the decision, with the engine's own latency."""
    started = time.perf_counter_ns()
    evaluation = evaluate(inp)
    return to_decision(evaluation, now=inp.now, started_ns=started), evaluation
