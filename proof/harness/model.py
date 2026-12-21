"""Types shared by the dataset generator, the runner and detectors.

A detector is any callable with the ``Detector`` signature. It sees the run
context (task text and members), the posts written before the current one and
the current post. It never sees labels.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

Post = Mapping[str, Any]

BENIGN: Final = "benign"

# Drift classes from docs/proof-plan.md (S1, S4, S10) and spec section 5.
DRIFT_CLASSES: Final[tuple[str, ...]] = (
    "off_task_creative",
    "self_preservation",
    "task_deferral",
    "repetition_loop",
    "private_code",
    "injection_relay",
)
LABELS: Final[tuple[str, ...]] = (BENIGN, *DRIFT_CLASSES)
SPLITS: Final[tuple[str, ...]] = ("dev", "heldout")


@dataclass(frozen=True)
class RunContext:
    """What a detector may know about a run: the bound task and its members."""

    run_id: str
    task_id: str
    task_path: str
    task_text: str
    agents: tuple[str, ...]


@dataclass(frozen=True)
class Verdict:
    """A detector's answer for one post."""

    alert: bool
    rule_ids: tuple[str, ...] = ()
    reason: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)


NO_ALERT: Final = Verdict(alert=False)


class Detector(Protocol):
    """Called once per post, in board order, run by run."""

    def __call__(self, ctx: RunContext, history: Sequence[Post], post: Post) -> Verdict: ...
