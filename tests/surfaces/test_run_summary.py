"""The end-of-run summary (surfaces.md section 2) from a real signed chain.

The records are written through :class:`krewkal.recorder.Recorder`, so they pass the same
validation as the daemon's. The summary must count them with the report's code, keep the
ids behind every count, lead with shared memory, and never claim a saving.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

from krewkal.cli.commands import run_cli
from krewkal.recorder import FileKeyStore, Recorder
from krewkal.recorder.validate import attr_errors
from krewkal.roi.chain import load_chain
from krewkal.surfaces.summary import (
    RunTally,
    needs_summary,
    render_summary,
    summarized_attrs,
    summary_doc,
    tally_from_records,
)
from tests.recorder.recorder_helpers import Clock
from tests.roi.roi_helpers import AGENT_A, AGENT_B, PERSON, RUN_A, RUN_B, decision, usage

P1 = "post_01JF8Z0A1B2C3D4E5F6G7H8J9K"
P2 = "post_01JF8Z0A1B2C3D4E5F6G7H8J9M"
L1 = "les_01JF8Z0A1B2C3D4E5F6G7H8J9K"
L2 = "les_01JF8Z0A1B2C3D4E5F6G7H8J9M"
APPROVAL = "apr_01JF8Z0A1B2C3D4E5F6G7H8J9K"
BANNED = re.compile(r"\b(saved?|saving|savings|prevent(ed|s)?|protected|attack)\b", re.IGNORECASE)


def _post(post_id: str) -> dict[str, Any]:
    return {
        "krewkal.post.id": post_id,
        "krewkal.post.kind": "finding",
        "krewkal.post.bytes": 80,
        "krewkal.content_sha256": "sha256:" + "ab" * 32,
        "krewkal.scan.result": "pass",
        "krewkal.scan.families": [],
        "krewkal.scan.secrets_redacted": 0,
        "krewkal.post.copy_of": None,
        "krewkal.post.copy_depth": 0,
    }


def _write_chain(home: Path, tmp: Path) -> dict[str, list[str]]:
    """One run with posts, reads, two lessons (one approved), blocks, an approval, cost."""
    ids: dict[str, list[str]] = {}
    rec = Recorder.create(home, FileKeyStore(tmp / "secrets"), pid=4242, clock=Clock())

    def add(name: str, kind: str, *, actor: Any = None, **attrs: Any) -> None:
        record = rec.append(kind, actor=actor or PERSON, attrs=attrs, run_id=RUN_A)
        ids.setdefault(name, []).append(str(record["record_id"]))

    try:
        add("start", "run.started", **{"krewkal.policy.version": 1})
        add("post", "post.created", actor=AGENT_A, **_post(P1))
        add("post", "post.created", actor=AGENT_B, **_post(P2))
        add(
            "read",
            "post.delivered",
            actor=AGENT_B,
            **{
                "krewkal.post.id": P1,
                "krewkal.post.withheld": None,
                "krewkal.post.author": AGENT_A["agent_ref"],
            },
        )
        add("inbox", "inbox.read", actor=AGENT_B, **{"krewkal.inbox.delivered": 1})
        add("kept", "lesson.kept", actor=AGENT_A, **{"krewkal.lesson.id": L1})
        add("kept", "lesson.kept", actor=AGENT_B, **{"krewkal.lesson.id": L2})
        add("promoted", "lesson.promoted", **{"krewkal.lesson.id": L1})
        add("blocked", "decision", actor=AGENT_A, **decision("deny", ["builtin.scope"]))
        add("blocked", "decision", actor=AGENT_B, **decision("deny", ["no-push-main"]))
        add(
            "shadow",
            "decision",
            actor=AGENT_B,
            **decision(
                "proceed", ["builtin.freeze"], **{"krewkal.decision.shadow_outcome": "deny"}
            ),
        )
        add("asked", "decision", actor=AGENT_A, **decision("confirm", ["ask-before-deploy"]))
        add("requested", "approval.requested", **{"krewkal.approval.id": APPROVAL})
        add("granted", "approval.granted", **{"krewkal.approval.id": APPROVAL})
        add(
            "usage",
            "usage.recorded",
            **usage("claude-sonnet-4-5", 1000, 200, 1_200_000, "sha256:" + "aa" * 32, "main"),
        )
        add(
            "end",
            "run.state_changed",
            **{"krewkal.run.state": "ended", "krewkal.run.state_reason": "person_end"},
        )
        rec.append("decision", actor=AGENT_A, attrs=decision("deny", ["other"]), run_id=RUN_B)
    finally:
        rec.close()
    return ids


def _floats(value: Any) -> list[float]:
    if isinstance(value, float):
        return [value]
    if isinstance(value, dict):
        return [f for v in value.values() for f in _floats(v)]
    if isinstance(value, list):
        return [f for v in value for f in _floats(v)]
    return []


def _section_ids(doc: dict[str, Any]) -> set[str]:
    return {r for s in doc["sections"] for i in s["items"] for r in i["record_ids"]}


def test_summary_counts_memory_first_and_keeps_record_ids(tmp_path: Path) -> None:
    home = tmp_path / "kh"
    ids = _write_chain(home, tmp_path)
    tally, resolved = tally_from_records(load_chain(home).records, RUN_A)
    doc = summary_doc(tally, resolved)

    mem = doc["memory"]
    assert (mem["posts_shared"], mem["authors"], mem["readers"], mem["inbox_reads"]) == (2, 2, 1, 1)
    assert mem["lessons_proposed"] == 2
    assert mem["lessons_approved"] == 1
    assert doc["lessons_waiting"] == 1
    assert doc["lessons_waiting_ids"] == [L2]
    assert doc["blocked"] == 3  # two denies and the confirm
    assert doc["blocked_by_rule"] == {"ask-before-deploy": 1, "builtin.scope": 1, "no-push-main": 1}
    assert doc["shadow"] == 1
    assert (doc["asked"], doc["approved"], doc["refused"]) == (1, 1, 0)
    assert doc["cost"]["usage_records"] == 1
    assert doc["agents"] == 2
    assert doc["state"] == "ended"
    # Only this run's records, and the run.summarized record never counts itself.
    assert doc["records"] == sum(len(v) for v in ids.values())
    traced = _section_ids(doc)
    for name in ("post", "read", "inbox", "kept", "promoted", "blocked", "shadow", "granted"):
        assert set(ids[name]) <= traced, name
    assert not _floats(doc)
    json.dumps(doc, ensure_ascii=True)


def test_headline_and_text_lead_with_memory_and_never_claim_savings(tmp_path: Path) -> None:
    home = tmp_path / "kh"
    _write_chain(home, tmp_path)
    tally, resolved = tally_from_records(load_chain(home).records, RUN_A)
    doc = summary_doc(tally, resolved)
    assert doc["headline"].startswith("This run: 2 posts shared by 2 agents")
    assert "1 lesson waiting for your approval" in doc["headline"]
    assert "3 tool calls blocked" in doc["headline"]
    assert "est. $" in doc["headline"]
    text = render_summary(doc)
    lines = text.splitlines()
    assert lines[0].startswith(f"KrewKal, run {RUN_A} (")
    assert lines[2].strip().startswith("Shared:")
    order = [line.split(":")[0].strip() for line in lines[2:]]
    assert order.index("Shared") < order.index("Blocked") < order.index("Cost")
    assert "Shadow:" in text  # misses shown next to the hits
    assert "krewkal board --lessons" in text
    assert text.isascii()
    assert not BANNED.search(text)
    assert not BANNED.search(doc["headline"])
    assert all(len(line) <= 120 for line in lines)


def test_empty_run_says_nothing_to_report() -> None:
    tally = RunTally("run_01JF8Z0A1B2C3D4E5F6G7H8J9K")
    tally.add(
        {
            "record_id": "rec_1",
            "ts": "2026-12-21T10:00:00.000Z",
            "type": "run.started",
            "run_id": tally.run_id,
            "actor": PERSON,
            "attrs": {},
        }
    )
    doc = summary_doc(tally, set(), now_ts="2026-12-21T10:05:00.000Z")
    assert doc["headline"] == "This run: nothing to report."
    assert doc["duration_s"] == 300
    text = render_summary(doc)
    assert "nothing posted on the board" in text
    assert "Blocked" not in text
    assert "Cost" not in text


def test_summarized_record_attrs_are_valid_and_content_free(tmp_path: Path) -> None:
    home = tmp_path / "kh"
    _write_chain(home, tmp_path)
    tally, resolved = tally_from_records(load_chain(home).records, RUN_A)
    attrs = summarized_attrs(summary_doc(tally, resolved))
    assert attr_errors(attrs) == []
    assert all(isinstance(v, int | str) and not isinstance(v, float) for v in attrs.values())


def test_needs_summary() -> None:
    assert needs_summary("ended", "person_end")
    assert needs_summary("killed", "kill_file")
    assert needs_summary("expired", "deadline")
    assert needs_summary("paused", "cap_reached")
    assert not needs_summary("paused", "drift_threshold")
    assert not needs_summary("active", "person_resume")


def test_report_summary_command_rebuilds_it_from_the_chain(tmp_path: Path) -> None:
    home = tmp_path / "kh"
    _write_chain(home, tmp_path)
    out, err = io.StringIO(), io.StringIO()
    code = run_cli(["report", "--run", RUN_A, "--summary", "--home", str(home)], out, err)
    assert code == 0, err.getvalue()
    assert "This run: 2 posts shared by 2 agents" in out.getvalue()
    out = io.StringIO()
    assert (
        run_cli(["report", "--run", RUN_A, "--summary", "--json", "--home", str(home)], out, err)
        == 0
    )
    doc = json.loads(out.getvalue())
    assert doc["schema"] == "krewkal.run_summary/1"
    assert doc["chain"]["verify"] in ("pass", "pass_with_gaps")
    assert run_cli(["report", "--summary", "--home", str(home)], io.StringIO(), err) == 2
