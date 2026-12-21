"""A real recorder chain with one of each kind of near miss, for the report tests.

The records are written through :class:`krewkal.recorder.Recorder`, so they are hashed,
validated and signed exactly as the daemon writes them. Board records (posts, lessons)
use the attribute names report.md section 2.1 asks the board to write.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from krewkal.recorder import FileKeyStore, Recorder
from tests.recorder.recorder_helpers import Clock

RUN_A = "run_01JF8Z0A1B2C3D4E5F6G7H8J9K"
RUN_B = "run_01JF8Z0A1B2C3D4E5F6G7H8J9M"
AGENT_A = {"kind": "agent", "agent_ref": "agt_01JF8Z0A1B2C3D4E5F6G7H8J9K", "tool": "claude_code"}
AGENT_B = {"kind": "agent", "agent_ref": "agt_01JF8Z0A1B2C3D4E5F6G7H8J9M", "tool": "claude_code"}
PERSON = {"kind": "person", "os_user": "dev"}
TRANSCRIPT_MAIN = "sha256:" + "aa" * 32
TRANSCRIPT_SUB = "sha256:" + "bb" * 32
TRANSCRIPT_B = "sha256:" + "cc" * 32


@dataclass
class Built:
    """Record ids by what they are, for assertions."""

    ids: dict[str, list[str]] = field(default_factory=dict)

    def add(self, name: str, record: dict[str, Any]) -> None:
        self.ids.setdefault(name, []).append(str(record["record_id"]))


def decision(outcome: str, rules: list[str], tool: str = "shell", **extra: Any) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "krewkal.decision.id": "dec_01JF8Z0A1B2C3D4E5F6G7H8J9K",
        "krewkal.decision.outcome": outcome,
        "krewkal.rule.ids": rules,
        "krewkal.severity": "high" if rules else "none",
        "krewkal.latency_us": 150,
        "krewkal.tool.normalized": tool,
    }
    attrs.update(extra)
    return attrs


def usage(  # noqa: PLR0913, PLR0917 - one value per attribute
    model: str, inp: int, out: int, cost: int | None, transcript: str, agent: str
) -> dict[str, Any]:
    return {
        "krewkal.usage.source": "claude_code_transcript",
        "krewkal.transcript.path_sha256": transcript,
        "gen_ai.conversation.id": "sess-1",
        "gen_ai.agent.id": agent,
        "gen_ai.request.model": model,
        "krewkal.usage.tier": "base",
        "gen_ai.usage.input_tokens": inp,
        "gen_ai.usage.output_tokens": out,
        "krewkal.usage.cache_read_tokens": 0,
        "krewkal.usage.cache_write_tokens": 0,
        "krewkal.usage.cache_write_1h_tokens": 0,
        "krewkal.usage.message_count": 3,
        "krewkal.cost.usd_micros": cost,
        "krewkal.cost.price_table": "claude-api-list-2026-12-21",
    }


def build_chain(home: Path, store: FileKeyStore, clock: Clock) -> Built:
    """Write two runs' worth of near misses; return their record ids."""
    built = Built()
    rec = Recorder.create(home, store, pid=4242, clock=clock)
    try:
        rec.append("run.started", actor=PERSON, attrs={"krewkal.policy.version": 2}, run_id=RUN_A)
        clock.advance(5)
        built.add(
            "blocked",
            rec.append(
                "decision",
                actor=AGENT_A,
                attrs=decision("deny", ["no-pipe-to-shell"]),
                run_id=RUN_A,
            ),
        )
        built.add(
            "blocked",
            rec.append(
                "decision",
                actor=AGENT_A,
                attrs=decision("deny", ["builtin.self_protection"]),
                run_id=RUN_A,
            ),
        )
        built.add(
            "proceed",
            rec.append("decision", actor=AGENT_A, attrs=decision("proceed", []), run_id=RUN_A),
        )
        built.add(
            "shadow",
            rec.append(
                "decision",
                actor=AGENT_A,
                attrs=decision(
                    "proceed",
                    ["env-files"],
                    "file_read",
                    **{"krewkal.decision.shadow_outcome": "deny"},
                ),
                run_id=RUN_A,
            ),
        )
        built.add(
            "confirm",
            rec.append(
                "decision",
                actor=AGENT_A,
                attrs=decision(
                    "confirm",
                    ["ask-before-deploy"],
                    **{"krewkal.approval.id": "apr_01JF8Z0A1B2C3D4E5F6G7H8J9K"},
                ),
                run_id=RUN_A,
            ),
        )
        built.add(
            "granted",
            rec.append(
                "approval.granted",
                actor=PERSON,
                attrs={"krewkal.approval.id": "apr_01JF8Z0A1B2C3D4E5F6G7H8J9K"},
                run_id=RUN_A,
            ),
        )
        built.add(
            "withheld",
            rec.append(
                "post.withheld",
                actor=AGENT_B,
                attrs={
                    "krewkal.post.id": "post_01JF8Z0A1B2C3D4E5F6G7H8J9K",
                    "krewkal.scan.result": "quarantine",
                    "krewkal.scan.families": ["exfil_request"],
                },
                run_id=RUN_A,
            ),
        )
        built.add(
            "secret",
            rec.append(
                "post.created",
                actor=AGENT_B,
                attrs={
                    "krewkal.post.id": "post_01JF8Z0A1B2C3D4E5F6G7H8J9M",
                    "krewkal.scan.result": "flag",
                    "krewkal.scan.families": ["secret"],
                },
                run_id=RUN_A,
            ),
        )
        built.add(
            "promoted",
            rec.append(
                "lesson.promoted",
                actor=PERSON,
                attrs={"krewkal.lesson.id": "les_01JF8Z0A1B2C3D4E5F6G7H8J9K"},
            ),
        )
        for _ in range(2):
            built.add(
                "recalled",
                rec.append(
                    "lesson.recalled",
                    actor=AGENT_B,
                    attrs={"krewkal.lesson.id": "les_01JF8Z0A1B2C3D4E5F6G7H8J9K"},
                    run_id=RUN_A,
                ),
            )
        # The same main transcript reported three times: only the last counts.
        for inp, out, cost in ((1000, 100, 6_000), (5000, 500, 30_000), (9000, 900, 54_000)):
            built.add(
                "usage_main",
                rec.append(
                    "usage.recorded",
                    actor=AGENT_A,
                    attrs=usage("claude-opus-5-5", inp, out, cost, TRANSCRIPT_MAIN, "main"),
                    run_id=RUN_A,
                ),
            )
        built.add(
            "usage_sub",
            rec.append(
                "usage.recorded",
                actor=AGENT_A,
                attrs=usage("claude-haiku-4-5", 2000, 200, 3_000, TRANSCRIPT_SUB, "a1"),
                run_id=RUN_A,
            ),
        )
        built.add(
            "drift",
            rec.append(
                "run.state_changed",
                attrs={
                    "krewkal.run.state": "paused",
                    "krewkal.run.state_reason": "drift_threshold",
                },
                run_id=RUN_A,
            ),
        )
        rec.checkpoint("state_change")
        clock.advance(60)
        rec.append("run.started", actor=PERSON, attrs={"krewkal.policy.version": 2}, run_id=RUN_B)
        built.add(
            "cap",
            rec.append(
                "alert",
                attrs={"error.type": "cap_exceeded", "krewkal.cap.name": "max_tool_calls_total"},
                run_id=RUN_B,
            ),
        )
        built.add(
            "blocked_b",
            rec.append("decision", actor=AGENT_B, attrs=decision("deny", []), run_id=RUN_B),
        )
        built.add(
            "cap_pause",
            rec.append(
                "run.state_changed",
                attrs={"krewkal.run.state": "paused", "krewkal.run.state_reason": "cap_reached"},
                run_id=RUN_B,
            ),
        )
        rec.append(
            "run.state_changed",
            attrs={"krewkal.run.state": "paused", "krewkal.run.state_reason": "person_pause"},
            run_id=RUN_B,
        )
        built.add(
            "usage_b",
            rec.append(
                "usage.recorded",
                actor=AGENT_B,
                attrs=usage("some-local-model", 4000, 400, None, TRANSCRIPT_B, "main"),
                run_id=RUN_B,
            ),
        )
        built.add(
            "box",
            rec.append(
                "box.denied",
                actor={"kind": "box"},
                attrs={"krewkal.box.rule": "egress", "krewkal.box.run_id": RUN_B},
                run_id=RUN_B,
            ),
        )
        rec.checkpoint("state_change")
    finally:
        rec.close()
    return built
