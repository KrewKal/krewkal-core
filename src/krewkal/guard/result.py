"""Result types for the safety checks.

The shapes here are what the board stores in a post's ``scan`` object
(docs/contracts/post.schema.json), what the MCP ``post`` tool returns, and
what decides whether a post is delivered quoted or as a withheld marker
(docs/contracts/post.md sections 3 to 5). Findings never contain matched text:
they carry a family name, a rule id, a weight and offsets, so they can be
recorded without copying content into the recorder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

MAX_STORED_FAMILIES = 16


class Verdict(StrEnum):
    """Outcome of the safety checks, mildest first."""

    PASS = "pass"  # noqa: S105 - stored and delivered
    FLAG = "flag"  # stored and delivered, alert raised
    QUARANTINE = "quarantine"  # stored with withheld=safety_check, alert raised
    REJECT = "reject"  # not stored, scan_rejected returned


_ORDER = {Verdict.PASS: 0, Verdict.FLAG: 1, Verdict.QUARANTINE: 2, Verdict.REJECT: 3}


def stricter(a: Verdict, b: Verdict) -> Verdict:
    """Return the more restrictive of two verdicts."""
    return a if _ORDER[a] >= _ORDER[b] else b


class Channel(StrEnum):
    """Where the scanned text comes from. The channel decides how findings map to a verdict."""

    A2A = "a2a"  # agent to agent: posts and lessons (untrusted)
    TASK_FILE = "task_file"  # the run's task file, checked before a run starts


Kind = Literal["injection", "encoding", "unicode", "secret", "limit"]


@dataclass(frozen=True, slots=True)
class Finding:
    """One check that fired. Content-free: no matched text is kept."""

    family: str
    kind: Kind
    rule: str
    weight: int
    field: str
    start: int
    end: int
    decoded: bool = False


@dataclass(frozen=True, slots=True)
class Redaction:
    """One secret replaced in a field. Offsets refer to the text before redaction."""

    field: str
    secret_type: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class ScanResult:
    """The verdict, the families that fired and a 0 to 100 score."""

    verdict: Verdict
    score_pct: int
    families: tuple[str, ...]
    findings: tuple[Finding, ...] = field(default=())

    @property
    def withheld(self) -> Literal["safety_check"] | None:
        """The post's ``withheld`` value implied by this result, if any."""
        if self.verdict in (Verdict.QUARANTINE, Verdict.REJECT):
            return "safety_check"
        return None

    @property
    def stored(self) -> bool:
        """False when the text must not be stored at all."""
        return self.verdict is not Verdict.REJECT

    @property
    def delivered_label(self) -> Literal["pass", "flag"] | None:
        """The ``scan`` attribute for quoted delivery, or None if the item is withheld."""
        if self.verdict is Verdict.PASS:
            return "pass"
        if self.verdict is Verdict.FLAG:
            return "flag"
        return None

    def post_scan(self) -> dict[str, object]:
        """The ``scan`` object stored on a post (post.schema.json ``scan``).

        Raises ValueError for a rejected result, which is never stored.
        """
        if self.verdict is Verdict.REJECT:
            raise ValueError("a rejected scan result is never stored")
        return {
            "result": str(self.verdict),
            "families": list(self.families[:MAX_STORED_FAMILIES]),
            "score_pct": self.score_pct,
        }


@dataclass(frozen=True, slots=True)
class CheckedPost:
    """A post's subject and body after the safety checks and the secret scan."""

    scan: ScanResult
    subject: str
    body: str
    redactions: tuple[Redaction, ...] = field(default=())

    @property
    def redacted(self) -> bool:
        """True when the secret scan replaced part of the text (MCP ``redacted``)."""
        return bool(self.redactions)
