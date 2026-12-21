"""Decision outcomes and how several of them combine (docs/contracts/decision.md).

The five outcome names and their meanings follow the Strands Agents SDK intervention
actions (``Proceed``, ``Deny``, ``Guide``, ``Confirm``, ``Transform``; Apache-2.0). This
module is written for KrewKal, not copied: decisions cross a process boundary, so an
outcome is plain data, a transform is declared rather than a callable, and Confirm is
satisfied only by a presence-checked grant, never by a typed answer. See
docs/PROVENANCE.md section 3a.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

Mode = Literal["enforce", "shadow"]
RunEffect = Literal["none", "pause", "kill"]


class Outcome(StrEnum):
    """What the adapter does with a call."""

    PROCEED = "proceed"
    DENY = "deny"
    GUIDE = "guide"
    CONFIRM = "confirm"
    TRANSFORM = "transform"


class Severity(StrEnum):
    """How serious a match is (common.schema.json ``severity``)."""

    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


SEVERITY_ORDER = tuple(Severity)


@dataclass(frozen=True)
class Proceed:
    """Allow unchanged. Adapters never turn this into a tool's "allow" that skips prompts."""

    outcome: Outcome = Outcome.PROCEED


@dataclass(frozen=True)
class Deny:
    """Block; ``reason`` is shown to the agent."""

    reason: str
    run_effect: RunEffect = "none"
    outcome: Outcome = Outcome.DENY


@dataclass(frozen=True)
class Guide:
    """Block and tell the agent what to do instead."""

    reason: str
    feedback: str
    outcome: Outcome = Outcome.GUIDE


@dataclass(frozen=True)
class Confirm:
    """Block until a person approves through the presence check."""

    reason: str
    outcome: Outcome = Outcome.CONFIRM


@dataclass(frozen=True)
class Transform:
    """Allow a changed version: redact the named fields (board only at P0)."""

    fields: tuple[str, ...]
    reason: str = ""
    outcome: Outcome = Outcome.TRANSFORM


Action = Proceed | Deny | Guide | Confirm | Transform


@dataclass(frozen=True)
class Match:
    """One rule that matched one call."""

    rule_id: str
    action: Action
    severity: Severity
    mode: Mode = "enforce"
    detail: str = ""
    """Content-free note on why it matched (for the record and the console)."""


def rank(action: Action) -> int:
    """Lower is more restrictive (decision.md section 3)."""
    if isinstance(action, Deny):
        return {"kill": 0, "pause": 1}.get(action.run_effect, 2)
    return {
        Outcome.CONFIRM: 3,
        Outcome.GUIDE: 4,
        Outcome.TRANSFORM: 5,
        Outcome.PROCEED: 6,
    }[action.outcome]


@dataclass(frozen=True)
class Composed:
    """The combined result of every match for one call."""

    action: Action
    shadow: Action | None
    rule_ids: tuple[str, ...]
    severity: Severity
    feedback: str


def compose(matches: list[Match]) -> Composed:
    """Combine matches: most restrictive enforce outcome wins; shadow kept apart."""
    enforce = [m for m in matches if m.mode == "enforce"]
    shadow = [m for m in matches if m.mode == "shadow"]
    winner: Action = Proceed()
    if enforce:
        winner = min((m.action for m in enforce), key=rank)
    shadow_winner = min((m.action for m in shadow), key=rank) if shadow else None
    feedback = " ".join(m.action.feedback for m in enforce if isinstance(m.action, Guide))
    if isinstance(winner, Guide):
        winner = Guide(reason=winner.reason, feedback=feedback)
    severity = max((m.severity for m in matches), key=SEVERITY_ORDER.index, default=Severity.NONE)
    rule_ids = tuple(dict.fromkeys(m.rule_id for m in matches))
    return Composed(winner, shadow_winner, rule_ids, severity, feedback)
