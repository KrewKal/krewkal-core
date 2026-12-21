"""Helpers shared by the recorder tests: a test clock, ids and a sample run."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta

from krewkal.recorder import Recorder

GIT = shutil.which("git") or "/usr/bin/git"
RUN_A = "run_01JF8Z0A1B2C3D4E5F6G7H8J9K"
RUN_B = "run_01JF8Z0A1B2C3D4E5F6G7H8J9M"
AGENT = {"kind": "agent", "agent_ref": "agt_01JF8Z0A1B2C3D4E5F6G7H8J9K", "tool": "claude_code"}


class Clock:
    """A clock that only moves when a test moves it."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def write_run(rec: Recorder, run_id: str = RUN_A, decisions: int = 3) -> None:
    """Append a short run: start, some decisions and a state change."""
    rec.append(
        "run.started",
        actor={"kind": "person", "os_user": "dev"},
        attrs={"krewkal.task.sha256": "sha256:" + "ab" * 32, "krewkal.policy.version": 3},
        run_id=run_id,
    )
    for index in range(decisions):
        rec.append(
            "decision",
            actor=AGENT,
            attrs={
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "Bash",
                "krewkal.decision.outcome": "proceed" if index % 2 else "deny",
                "krewkal.rule.ids": ["builtin.egress"],
                "krewkal.latency_us": 120 + index,
            },
            run_id=run_id,
        )
    rec.append("run.state_changed", attrs={"krewkal.run.state": "paused"}, run_id=run_id)
    rec.checkpoint("state_change")
