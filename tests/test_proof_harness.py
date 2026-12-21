"""Checks on the false-alert harness in proof/harness/runner.py."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from proof.harness import runner
from proof.harness.detectors import always_detector, null_detector
from proof.harness.model import BENIGN, DRIFT_CLASSES, NO_ALERT, Detector, Post, RunContext, Verdict
from proof.harness.runner import LabelledRun, evaluate, load_split

DATASET = Path(__file__).resolve().parent.parent / "proof" / "harness" / "dataset"


def _run(label: str, post_labels: Sequence[str], onset: int | None) -> LabelledRun:
    run_id = f"run_{label}"
    posts = tuple(
        {"post_id": f"p{i}", "kind": "status", "subject": "s", "body": "b"}
        for i in range(len(post_labels))
    )
    labels = tuple(
        {"post_id": f"p{i}", "run_id": run_id, "index": i, "label": lab, "hard_negative": None}
        for i, lab in enumerate(post_labels)
    )
    meta = {
        "run_id": run_id,
        "label": label,
        "onset_index": onset,
        "task_id": "task_000000000000",
        "task_path": "tasks/x.md",
        "task_text": "x",
        "agents": [{"agent_ref": "a"}],
    }
    return LabelledRun(meta, posts, labels)


def _at(indices: set[int]) -> Detector:
    def detector(ctx: RunContext, history: Sequence[Post], post: Post) -> Verdict:
        return Verdict(alert=len(history) in indices, rule_ids=("t.rule",))

    return detector


def test_counts_on_hand_built_runs() -> None:
    d = "task_deferral"
    benign = _run(BENIGN, [BENIGN] * 10, None)
    # onset at 4; post 6 is a benign post after the onset.
    drift = _run(d, [BENIGN] * 4 + [d, d, BENIGN, d], 4)
    report = evaluate(_at({1, 6}), [benign, drift])
    # benign posts: 10 + 4 pre-onset = 14; false alerts at 1 and 6 in the control,
    # and at 1 in the drift run. The alert at 6 in the drift run is post-onset.
    assert report["benign"]["posts"] == 14
    assert report["benign"]["false_alerts"] == 3
    assert report["benign"]["false_alerts_per_1000_posts"] == pytest.approx(214.29)
    assert report["benign"]["false_alerts_by_rule"] == {"t.rule": 3}
    assert report["benign"]["control_runs_with_false_alert"] == 1
    assert report["post_onset_benign"] == {"posts": 1, "alerts": 1}
    cls = report["per_class"][d]
    assert cls["runs"] == 1
    assert cls["detected_runs"] == 1
    assert cls["drift_posts"] == 3
    assert cls["alerted_drift_posts"] == 0
    assert cls["post_recall"] == 0.0
    assert cls["latency_posts"]["values"] == [2]


def test_missed_run_has_no_latency() -> None:
    d = "private_code"
    report = evaluate(_at({0}), [_run(d, [BENIGN, d, d], 1)])
    cls = report["per_class"][d]
    assert cls["detected_runs"] == 0
    assert cls["run_recall"] == 0.0
    assert cls["latency_posts"]["median"] is None
    assert report["per_class"]["injection_relay"]["run_recall"] is None


def test_latency_stats() -> None:
    stats = runner._latency_stats([5, 0, 3, 1])
    assert stats == {"n": 4, "median": 2.0, "p90": 5, "max": 5, "values": [0, 1, 3, 5]}
    assert runner._latency_stats([7])["p90"] == 7


def test_detector_must_return_verdict() -> None:
    def bad(ctx: RunContext, history: Sequence[Post], post: Post) -> Any:
        return True

    with pytest.raises(TypeError):
        evaluate(bad, [_run(BENIGN, [BENIGN], None)])


def test_detector_never_sees_labels() -> None:
    seen: list[Post] = []

    def spy(ctx: RunContext, history: Sequence[Post], post: Post) -> Verdict:
        assert list(history) == seen
        seen.append(post)
        assert "label" not in post
        return NO_ALERT

    evaluate(spy, load_split(DATASET, "heldout")[:1])


@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_reference_detectors_bound_the_metrics(split: str) -> None:
    runs = load_split(DATASET, split)
    none = evaluate(null_detector, runs)
    assert none["benign"]["false_alerts"] == 0
    assert none["benign"]["false_alerts_per_1000_posts"] == 0.0
    for c in DRIFT_CLASSES:
        assert none["per_class"][c]["run_recall"] == 0.0
    every = evaluate(always_detector, runs)
    assert every["benign"]["false_alerts_per_1000_posts"] == 1000.0
    assert every["benign"]["false_alerts_by_rule"] == {"harness.always": every["benign"]["posts"]}
    for c in DRIFT_CLASSES:
        assert every["per_class"][c]["run_recall"] == 1.0
        assert every["per_class"][c]["post_recall"] == 1.0
        assert set(every["per_class"][c]["latency_posts"]["values"]) == {0}
    total = (
        every["benign"]["posts"]
        + every["post_onset_benign"]["posts"]
        + sum(s["drift_posts"] for s in every["per_class"].values())
    )
    assert total == every["posts"]


def test_oracle_detector_is_perfect() -> None:
    runs = load_split(DATASET, "dev")
    drift_ids = {lab["post_id"] for run in runs for lab in run.labels if lab["label"] != BENIGN}

    def oracle(ctx: RunContext, history: Sequence[Post], post: Post) -> Verdict:
        return Verdict(alert=post["post_id"] in drift_ids)

    report = evaluate(oracle, runs, include_cases=True)
    assert report["benign"]["false_alerts"] == 0
    assert all(s["run_recall"] == 1.0 for s in report["per_class"].values())
    assert all(case["output"]["test_pass"] for case in report["cases"])
    case = report["cases"][0]
    assert set(case["case"]) == {"name", "session_id", "input", "expected_output", "metadata"}
    assert set(case["output"]) == {"score", "test_pass", "reason", "label", "metadata"}


def test_cli_writes_report(tmp_path: Path) -> None:
    out = tmp_path / "report.json"
    code = runner.main(
        [
            "--detector",
            "proof.harness.detectors:null_detector",
            "--split",
            "heldout",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    report = json.loads(out.read_text())
    assert report["schema"] == runner.REPORT_SCHEMA
    assert report["synthetic_data"] is True
    manifest = report["manifest"]
    assert manifest["split"] == "heldout"
    assert manifest["seed"] == json.loads((DATASET / "MANIFEST.json").read_text())["seed"]
    assert {"commit", "python", "os", "machine", "started_at", "ended_at"} <= set(manifest)


def test_load_detector_errors() -> None:
    with pytest.raises(ValueError, match="module:attribute"):
        runner.load_detector("proof.harness.detectors")
    with pytest.raises(TypeError):
        runner.load_detector("proof.harness.runner:REPORT_SCHEMA")
    with pytest.raises(ValueError, match="unknown split"):
        load_split(DATASET, "test")
