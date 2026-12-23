"""Per-run and per-period figures count only their own records (field report issue 10).

One recorder holds every session's records, and a transcript's usage totals are
cumulative over the whole session. A session that started before a run, or spans two
runs, must not have its earlier spend counted again in each run.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from krewkal.cli.commands import run_cli
from krewkal.core.schemas import problems
from krewkal.recorder import FileKeyStore, Recorder
from krewkal.roi.chain import load_chain
from krewkal.roi.report import build_report, render_text
from krewkal.roi.usage import UsageLedger, cost_section, scope_usage
from krewkal.surfaces.summary import RunTally, summary_doc, tally_from_records
from tests.recorder.recorder_helpers import Clock
from tests.roi.roi_helpers import AGENT_A, AGENT_B, PERSON, RUN_A, RUN_B, usage

T1 = "sha256:" + "11" * 32
T2 = "sha256:" + "22" * 32
NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)


def _rec(seq: int, run_id: str | None, inp: int, cost: int | None, t: str = T1) -> dict[str, Any]:
    return {
        "record_id": f"rec_{seq:04d}",
        "seq": seq,
        "type": "usage.recorded",
        "run_id": run_id,
        "attrs": usage("claude-opus-5-5", inp, inp // 10, cost, t, "main"),
    }


def test_scope_usage_counts_increases_per_run() -> None:
    history = [
        _rec(1, None, 1000, 100),  # before any run
        _rec(2, RUN_A, 1500, 150),
        _rec(3, RUN_A, 2000, 200),
        _rec(4, RUN_B, 2600, 260),
    ]
    scoped = {r["record_id"]: r["attrs"] for r in scope_usage(history)}
    assert scoped["rec_0002"]["gen_ai.usage.input_tokens"] == 500
    assert scoped["rec_0003"]["gen_ai.usage.input_tokens"] == 1000
    assert scoped["rec_0003"]["krewkal.cost.usd_micros"] == 100
    assert scoped["rec_0004"]["gen_ai.usage.input_tokens"] == 600
    assert scoped["rec_0001"]["gen_ai.usage.input_tokens"] == 1000


def test_scope_usage_restart_counts_in_full_and_keeps_unpriced() -> None:
    history = [_rec(1, RUN_A, 5000, 500), _rec(2, RUN_A, 300, None)]
    scoped = scope_usage(history)
    assert scoped[1]["attrs"]["gen_ai.usage.input_tokens"] == 5300
    assert scoped[1]["attrs"]["krewkal.cost.usd_micros"] is None


def test_cost_section_with_history_counts_only_the_kept_runs_share() -> None:
    history = [_rec(1, None, 1000, 100), _rec(2, RUN_A, 1500, 150), _rec(3, RUN_B, 2600, 260)]
    run_b = [history[2]]
    section = cost_section(run_b, {}, history=history)
    assert section["total"]["input_tokens"] == 1100
    assert section["total"]["cost_usd_micros"] == 110
    # Without history the record's own cumulative total is all that is known.
    assert cost_section(run_b, {})["total"]["cost_usd_micros"] == 260
    whole = cost_section(history, {}, history=history)
    assert whole["total"]["cost_usd_micros"] == 260
    assert {r["run_id"]: r["cost_usd_micros"] for r in whole["runs"]} == {
        None: 100,
        RUN_A: 50,
        RUN_B: 110,
    }


def test_ledger_and_tally_keep_the_baseline_once() -> None:
    ledger = UsageLedger()
    tally = RunTally(RUN_B)
    before = _rec(1, RUN_A, 1000, 100)
    assert ledger.observe(before) is None
    first = _rec(2, RUN_B, 1800, 180)
    tally.note_prior(first, ledger.observe(first))
    tally.add(first)
    second = _rec(3, RUN_B, 2000, 200)
    tally.note_prior(second, ledger.observe(second))
    tally.add(second)
    assert list(tally.usage_prior.values()) == [before]
    doc = summary_doc(tally, set())
    assert doc["cost"]["cost_usd_micros"] == 100
    assert ledger.observe({"type": "decision"}) is None


def _chain(home: Path, tmp: Path) -> None:
    """A session that starts outside any run, joins run A, then run B; plus run B posts."""
    clock = Clock()
    rec = Recorder.create(home, FileKeyStore(tmp / "secrets"), pid=4242, clock=clock)

    def add(kind: str, run_id: str | None, actor: Any = PERSON, **attrs: Any) -> None:
        clock.advance(60)
        rec.append(kind, actor=actor, attrs=attrs, run_id=run_id)

    try:
        add("usage.recorded", None, **usage("claude-opus-5-5", 10_000, 1000, 1_000_000, T1, "m"))
        add("run.started", RUN_A, **{"krewkal.policy.version": 1})
        add(
            "post.created",
            RUN_A,
            actor=AGENT_A,
            **{"krewkal.post.id": "post_01JF8Z0A1B2C3D4E5F6G7H8J9K", "krewkal.post.kind": "x"},
        )
        add("usage.recorded", RUN_A, **usage("claude-opus-5-5", 12_000, 1200, 1_200_000, T1, "m"))
        add(
            "run.state_changed",
            RUN_A,
            **{"krewkal.run.state": "ended", "krewkal.run.state_reason": "person_end"},
        )
        add("run.started", RUN_B, **{"krewkal.policy.version": 1})
        add("usage.recorded", RUN_B, **usage("claude-opus-5-5", 15_000, 1500, 1_500_000, T1, "m"))
        add("usage.recorded", RUN_B, **usage("claude-haiku-4-5", 2000, 200, 3_000, T2, "a1"))
        add("inbox.read", RUN_B, actor=AGENT_B, **{"krewkal.inbox.delivered": 0})
        add(
            "decision",
            RUN_B,
            actor=AGENT_B,
            **{
                "krewkal.decision.id": "dec_01JF8Z0A1B2C3D4E5F6G7H8J9K",
                "krewkal.decision.outcome": "deny",
                "krewkal.rule.ids": ["builtin.scope"],
                "krewkal.severity": "medium",
                "krewkal.latency_us": 10,
                "krewkal.tool.normalized": "shell",
            },
        )
    finally:
        rec.close()


def test_report_runs_and_rollup_use_only_each_runs_records(tmp_path: Path) -> None:
    home = tmp_path / "kh"
    _chain(home, tmp_path)
    doc = build_report(home, since=NOW - timedelta(days=1), now=NOW)
    assert problems("report", doc) == []
    runs = {r["run_id"]: r for r in doc["runs"]}
    assert set(runs) == {RUN_A, RUN_B}
    assert runs[RUN_A]["posts_shared"] == 1
    assert runs[RUN_A]["inbox_reads"] == 0
    assert runs[RUN_A]["blocked"] == 0
    assert runs[RUN_A]["cost_usd_micros"] == 200_000  # 1.2M minus the 1.0M before the run
    assert runs[RUN_A]["state"] == "ended"
    assert runs[RUN_B]["posts_shared"] == 0
    assert runs[RUN_B]["inbox_reads"] == 1
    assert runs[RUN_B]["blocked"] == 1
    assert runs[RUN_B]["cost_usd_micros"] == 300_000 + 3_000
    roll = doc["rollup"]
    assert roll["runs"] == 2
    assert roll["posts_shared"] == 1
    assert roll["inbox_reads"] == 1
    assert roll["blocked"] == 1
    assert roll["repeats_avoided"] is None
    # The period's total is the transcript's real spend, counted once.
    assert roll["cost_usd_micros"] == 1_500_000 + 3_000
    assert doc["usage"]["total"]["cost_usd_micros"] == 1_503_000
    text = render_text(doc)
    assert "RUNS IN THIS PERIOD (2)" in text
    assert "Repeats avoided: not measured" in text


def test_report_for_one_run_and_its_summary_agree(tmp_path: Path) -> None:
    home = tmp_path / "kh"
    _chain(home, tmp_path)
    one = build_report(home, since=NOW - timedelta(days=1), now=NOW, run_id=RUN_B)
    assert one["usage"]["total"]["cost_usd_micros"] == 303_000
    assert one["memory"]["posts_shared"] == 0
    tally, resolved = tally_from_records(load_chain(home).records, RUN_B)
    assert summary_doc(tally, resolved)["cost"]["cost_usd_micros"] == 303_000


def test_report_since_1d_from_the_cli(tmp_path: Path) -> None:
    home = tmp_path / "kh"
    _chain(home, tmp_path)
    stdout, stderr = io.StringIO(), io.StringIO()
    code = run_cli(
        ["report", "--home", str(home), "--since", "2026-12-21T00:00:00Z", "--json"],
        stdout=stdout,
        stderr=stderr,
    )
    assert code == 0
    doc = json.loads(stdout.getvalue())
    assert doc["rollup"]["runs"] == 2
    assert [r["run_id"] for r in doc["runs"]] == [RUN_A, RUN_B]
