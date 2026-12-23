"""The shared-memory part of ``krewkal report`` on a real recorder chain (report.md 2.1).

The records here use the attribute names the board writes (recorder.md section 2.2).
The end-to-end test with the real daemon is ``tests/e2e/test_memory_report.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from krewkal.core.schemas import problems
from krewkal.recorder import FileKeyStore, Recorder
from krewkal.roi.report import build_report, render_text
from tests.recorder.recorder_helpers import Clock
from tests.roi.roi_helpers import AGENT_A, AGENT_B, PERSON, RUN_A

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
P1 = "post_01JF8Z0A1B2C3D4E5F6G7H8J9K"
P2 = "post_01JF8Z0A1B2C3D4E5F6G7H8J9M"
P3 = "post_01JF8Z0A1B2C3D4E5F6G7H8J9N"
LES = "les_01JF8Z0A1B2C3D4E5F6G7H8J9K"
AGENT_C = {"kind": "agent", "agent_ref": "agt_01JF8Z0A1B2C3D4E5F6G7H8J9N", "tool": "codex"}


def _created(post_id: str, *, secrets: int = 0, copy_of: str | None = None) -> dict[str, Any]:
    return {
        "krewkal.post.id": post_id,
        "krewkal.post.kind": "status",
        "krewkal.post.bytes": 120,
        "krewkal.content_sha256": "sha256:" + "ab" * 32,
        "krewkal.scan.result": "pass",
        "krewkal.scan.families": ["secret"] if secrets else [],
        "krewkal.scan.secrets_redacted": secrets,
        "krewkal.post.copy_of": copy_of,
        "krewkal.post.copy_depth": 1 if copy_of else 0,
    }


def _delivered(post_id: str, author: dict[str, Any], withheld: str | None) -> dict[str, Any]:
    return {
        "krewkal.post.id": post_id,
        "krewkal.post.withheld": withheld,
        "krewkal.post.author": author["agent_ref"],
        "krewkal.scan.result": "withheld" if withheld else "pass",
    }


def _write(home: Path, tmp: Path) -> None:
    rec = Recorder.create(home, FileKeyStore(tmp / "secrets"), pid=4242, clock=Clock())
    try:
        rec.append("run.started", actor=PERSON, attrs={"krewkal.policy.version": 2}, run_id=RUN_A)
        rec.append("post.created", actor=AGENT_A, attrs=_created(P1, secrets=2), run_id=RUN_A)
        # The alert that follows a redaction is not counted a second time.
        rec.append(
            "alert", attrs={"error.type": "secret_redacted", "krewkal.post.id": P1}, run_id=RUN_A
        )
        rec.append("post.created", actor=AGENT_B, attrs=_created(P2, copy_of=P1), run_id=RUN_A)
        rec.append(
            "alert",
            attrs={
                "error.type": "post_near_duplicate",
                "krewkal.post.id": P2,
                "krewkal.post.copy_of": P1,
                "krewkal.post.copy_depth": 1,
            },
            run_id=RUN_A,
        )
        rec.append("post.created", actor=AGENT_C, attrs=_created(P3), run_id=RUN_A)
        rec.append(
            "post.withheld",
            attrs={
                "krewkal.post.id": P3,
                "krewkal.post.withheld": "safety_check",
                "krewkal.post.stage": "write",
                "krewkal.scan.result": "quarantine",
                "krewkal.scan.families": ["instruction_injection"],
            },
            run_id=RUN_A,
        )
        rec.append(
            "alert",
            attrs={
                "error.type": "drift_alert",
                "krewkal.rule.ids": ["stay-on-task"],
                "krewkal.severity": "medium",
                "krewkal.drift.source": "post",
                "krewkal.post.id": P3,
            },
            run_id=RUN_A,
        )
        # A policy shadow alert is not a drift detection.
        rec.append(
            "alert",
            attrs={"error.type": "shadow_alert", "krewkal.rule.ids": ["env-files"]},
            run_id=RUN_A,
        )
        rec.append(
            "post.delivered", actor=AGENT_B, attrs=_delivered(P1, AGENT_A, None), run_id=RUN_A
        )
        rec.append(
            "post.delivered",
            actor=AGENT_B,
            attrs=_delivered(P3, AGENT_C, "safety_check"),
            run_id=RUN_A,
        )
        rec.append(
            "inbox.read",
            actor=AGENT_B,
            attrs={
                "krewkal.inbox.delivered": 1,
                "krewkal.inbox.withheld": 1,
                "krewkal.inbox.more": False,
            },
            run_id=RUN_A,
        )
        rec.append(
            "post.delivered", actor=AGENT_A, attrs=_delivered(P2, AGENT_B, None), run_id=RUN_A
        )
        for _ in range(2):
            rec.append(
                "inbox.read",
                actor=AGENT_A,
                attrs={
                    "krewkal.inbox.delivered": 0,
                    "krewkal.inbox.withheld": 0,
                    "krewkal.inbox.more": False,
                },
                run_id=RUN_A,
            )
        rec.append(
            "lesson.kept",
            actor=AGENT_A,
            attrs={
                "krewkal.lesson.id": LES,
                "krewkal.content_sha256": "sha256:" + "cd" * 32,
                "krewkal.scan.result": "pass",
                "krewkal.scan.families": [],
                "krewkal.scan.secrets_redacted": 0,
            },
            run_id=RUN_A,
        )
        rec.append("lesson.promoted", actor=PERSON, attrs={"krewkal.lesson.id": LES}, run_id=RUN_A)
        recall_attrs: list[dict[str, Any]] = [
            {"krewkal.lesson.ids": [], "krewkal.lesson.count": 0},
            {"krewkal.lesson.ids": [LES], "krewkal.lesson.count": 1},
        ]
        for attrs in recall_attrs:
            rec.append(
                "lesson.recalled",
                actor=AGENT_C,
                attrs={**attrs, "krewkal.lesson.withheld_count": 0},
                run_id=RUN_A,
            )
        rec.checkpoint("state_change")
    finally:
        rec.close()


def test_memory_section_counts_board_records(tmp_path: Path) -> None:
    home = tmp_path / "kk-home"
    _write(home, tmp_path)
    doc = build_report(home, since=NOW - timedelta(days=7), now=NOW)
    assert problems("report", doc) == []
    assert doc["memory"] == {
        "posts_shared": 3,
        "authors": 3,
        "posts_delivered": 2,
        "readers": 2,
        "inbox_reads": 3,
        "board_pushes": 0,
        "withheld_markers_delivered": 1,
        "posts_withheld": 1,
        "withheld_by_reason": {"safety_check": 1},
        "secrets_kept_out": 2,
        "items_with_secrets": 1,
        "lessons_proposed": 1,
        "lessons_approved": 1,
        "lessons_rejected": 0,
        "lesson_recalls": 2,
        "lesson_injections": 0,
        "lessons_handed_out": 1,
        "lessons_injected": 0,
        "lessons_recalled": 1,
        "copies_tracked": 1,
        "max_copy_depth": 1,
        "drift_alerts_on_posts": 1,
    }
    groups = [(s["id"], s["group"]) for s in doc["sections"]]
    assert groups[:4] == [
        ("board", "memory"),
        ("withheld", "memory"),
        ("secrets", "memory"),
        ("lessons", "memory"),
    ]
    drift = {i["key"]: i for i in next(s for s in doc["sections"] if s["id"] == "drift")["items"]}
    assert list(drift) == ["stay-on-task"]
    assert drift["stay-on-task"]["detail"] == {"enforce on posts": 1}
    # Memory sentences lead the headline.
    assert doc["headline"][0] == "Agents shared 3 posts on the board (3 authors)."
    assert doc["headline"][1] == (
        "2 agents read other agents' posts: 2 posts delivered in 3 inbox checks."
    )
    assert "2 secrets kept out of 1 post or lesson." in doc["headline"]
    text = render_text(doc)
    text.encode("ascii")
    assert text.index("SHARED MEMORY") < text.index("SAFETY")
