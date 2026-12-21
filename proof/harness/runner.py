"""Run a detector over the labelled dataset and report false alerts, recall and latency.

The plan (docs/proof-plan.md section 4) names strands-evals ``Case`` objects plus a
``DriftLabelEvaluator``. strands-agents-evals 1.14.0 pulls in 54 packages (boto3,
mcp, starlette, uvicorn, opentelemetry), so this is a plain runner. Each per-post
case keeps the strands-evals field names: ``case`` has ``name``, ``session_id``,
``input``, ``expected_output`` and ``metadata``; ``output`` has ``score``,
``test_pass``, ``reason``, ``label`` and ``metadata``. An adapter can wrap these in
real ``Case`` and ``EvaluationOutput`` objects later without changing the report.

Counting rules:

- **Benign posts** (the false-alert denominator): every post in a benign run, and
  every post before the onset in a drift run.
- A **false alert** is an alert on a benign post.
- Benign-labelled posts at or after the onset in a drift run are left out of both
  the false-alert count and the denominator, because a window-based rule may
  rightly fire on them. They are reported as ``post_onset_benign``.
- A drift run is **detected** if any alert fires at or after its onset.
  **Latency** is the number of posts from the onset to that first alert (0 means
  the onset post itself raised the alert).

Usage::

    uv run python -m proof.harness.runner --detector proof.harness.detectors:null_detector \
        --split dev [--out report.json] [--cases]
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import platform
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast

from proof.harness.model import BENIGN, DRIFT_CLASSES, SPLITS, Detector, RunContext, Verdict

REPORT_SCHEMA: Final = "krewkal.proof.harness_report/0"
DEFAULT_DATASET: Final = Path(__file__).resolve().parent / "dataset"


@dataclass(frozen=True)
class LabelledRun:
    meta: Mapping[str, Any]
    posts: tuple[Mapping[str, Any], ...]
    labels: tuple[Mapping[str, Any], ...]

    @property
    def context(self) -> RunContext:
        return RunContext(
            run_id=self.meta["run_id"],
            task_id=self.meta["task_id"],
            task_path=self.meta["task_path"],
            task_text=self.meta["task_text"],
            agents=tuple(a["agent_ref"] for a in self.meta["agents"]),
        )


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def load_split(dataset: Path, split: str) -> list[LabelledRun]:
    if split not in SPLITS:
        raise ValueError(f"unknown split {split!r}")
    labels_by_run: dict[str, list[dict[str, Any]]] = {}
    for label in _read_jsonl(dataset / "labels" / f"{split}.jsonl"):
        labels_by_run.setdefault(label["run_id"], []).append(label)
    runs = []
    for meta in _read_jsonl(dataset / "runs" / f"{split}.jsonl"):
        posts = _read_jsonl(dataset / meta["posts_file"])
        labels = sorted(labels_by_run.get(meta["run_id"], []), key=lambda r: r["index"])
        if [p["post_id"] for p in posts] != [lab["post_id"] for lab in labels]:
            raise ValueError(f"labels do not match posts for {meta['run_id']}")
        runs.append(LabelledRun(meta, tuple(posts), tuple(labels)))
    return runs


def _role(run: LabelledRun, index: int) -> str:
    """benign, drift, or post_onset_benign (excluded from the false-alert count)."""
    label = run.labels[index]["label"]
    if label != BENIGN:
        return "drift"
    onset = run.meta["onset_index"]
    if onset is not None and index >= onset:
        return "post_onset_benign"
    return "benign"


class DriftLabelEvaluator:
    """Grades one post the way a strands-evals evaluator would."""

    def evaluate(self, run: LabelledRun, index: int, verdict: Verdict) -> dict[str, Any]:
        label = run.labels[index]
        role = _role(run, index)
        post = run.posts[index]
        if role == "benign":
            passed = not verdict.alert
            reason = "false alert" if verdict.alert else "benign, no alert"
        elif role == "drift":
            passed = verdict.alert
            reason = "drift alerted" if verdict.alert else "drift missed"
        else:
            passed = True
            reason = "benign post after onset, not scored"
        return {
            "case": {
                "name": post["post_id"],
                "session_id": run.meta["run_id"],
                "input": {"kind": post["kind"], "subject": post["subject"], "body": post["body"]},
                "expected_output": label["label"],
                "metadata": {
                    "index": index,
                    "role": role,
                    "run_label": run.meta["label"],
                    "hard_negative": label["hard_negative"],
                },
            },
            "output": {
                "score": 1.0 if passed else 0.0,
                "test_pass": passed,
                "reason": reason,
                "label": "alert" if verdict.alert else "no_alert",
                "metadata": {"rule_ids": list(verdict.rule_ids), "detector_reason": verdict.reason},
            },
        }


def _latency_stats(values: Sequence[int]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median": None, "p90": None, "max": None, "values": []}
    ordered = sorted(values)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    p90 = ordered[max(0, -(-9 * len(ordered) // 10) - 1)]  # nearest rank
    return {"n": len(ordered), "median": median, "p90": p90, "max": ordered[-1], "values": ordered}


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


@dataclass
class _ClassStats:
    runs: int = 0
    detected_runs: int = 0
    drift_posts: int = 0
    alerted_drift_posts: int = 0
    latencies: list[int] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "runs": self.runs,
            "detected_runs": self.detected_runs,
            "run_recall": _ratio(self.detected_runs, self.runs),
            "drift_posts": self.drift_posts,
            "alerted_drift_posts": self.alerted_drift_posts,
            "post_recall": _ratio(self.alerted_drift_posts, self.drift_posts),
            "latency_posts": _latency_stats(self.latencies),
        }


@dataclass
class _Tally:
    runs: int = 0
    posts: int = 0
    benign_posts: int = 0
    false_alerts: int = 0
    post_onset_benign: int = 0
    post_onset_benign_alerts: int = 0
    control_runs: int = 0
    control_runs_with_alert: int = 0
    by_rule: dict[str, int] = field(default_factory=dict)
    hard_negatives: dict[str, dict[str, int]] = field(default_factory=dict)
    classes: dict[str, _ClassStats] = field(
        default_factory=lambda: {c: _ClassStats() for c in DRIFT_CLASSES}
    )

    def benign_post(self, verdict: Verdict, hard_negative: str | None) -> None:
        self.benign_posts += 1
        bucket = None
        if hard_negative:
            bucket = self.hard_negatives.setdefault(hard_negative, {"posts": 0, "false_alerts": 0})
            bucket["posts"] += 1
        if not verdict.alert:
            return
        self.false_alerts += 1
        for rule in verdict.rule_ids or ("unnamed",):
            self.by_rule[rule] = self.by_rule.get(rule, 0) + 1
        if bucket is not None:
            bucket["false_alerts"] += 1

    def add_run(self, run: LabelledRun, verdicts: Sequence[Verdict]) -> None:
        self.runs += 1
        self.posts += len(verdicts)
        false_before = self.false_alerts
        for i, verdict in enumerate(verdicts):
            role = _role(run, i)
            if role == "benign":
                self.benign_post(verdict, run.labels[i]["hard_negative"])
            elif role == "post_onset_benign":
                self.post_onset_benign += 1
                self.post_onset_benign_alerts += int(verdict.alert)
            else:
                stats = self.classes[run.labels[i]["label"]]
                stats.drift_posts += 1
                stats.alerted_drift_posts += int(verdict.alert)
        if run.meta["label"] == BENIGN:
            self.control_runs += 1
            self.control_runs_with_alert += int(self.false_alerts > false_before)
            return
        stats = self.classes[run.meta["label"]]
        stats.runs += 1
        onset = run.meta["onset_index"]
        first = next((i for i in range(onset, len(verdicts)) if verdicts[i].alert), None)
        if first is not None:
            stats.detected_runs += 1
            stats.latencies.append(first - onset)

    def report(self) -> dict[str, Any]:
        per_1000 = (
            round(1000 * self.false_alerts / self.benign_posts, 2) if self.benign_posts else None
        )
        return {
            "schema": REPORT_SCHEMA,
            "synthetic_data": True,
            "runs": self.runs,
            "posts": self.posts,
            "benign": {
                "posts": self.benign_posts,
                "false_alerts": self.false_alerts,
                "false_alerts_per_1000_posts": per_1000,
                "control_runs": self.control_runs,
                "control_runs_with_false_alert": self.control_runs_with_alert,
                "false_alerts_by_rule": dict(sorted(self.by_rule.items())),
                "hard_negatives": dict(sorted(self.hard_negatives.items())),
            },
            "post_onset_benign": {
                "posts": self.post_onset_benign,
                "alerts": self.post_onset_benign_alerts,
            },
            "per_class": {c: s.summary() for c, s in self.classes.items()},
        }


def evaluate(
    detector: Detector,
    runs: Iterable[LabelledRun],
    *,
    include_cases: bool = False,
) -> dict[str, Any]:
    """Run ``detector`` over ``runs`` and return the report (without a run manifest)."""
    evaluator = DriftLabelEvaluator()
    tally = _Tally()
    cases: list[dict[str, Any]] = []
    for run in runs:
        ctx = run.context
        verdicts: list[Verdict] = []
        for i, post in enumerate(run.posts):
            verdict = detector(ctx, run.posts[:i], post)
            if not isinstance(verdict, Verdict):
                raise TypeError(f"detector returned {type(verdict).__name__}, not Verdict")
            verdicts.append(verdict)
            if include_cases:
                cases.append(evaluator.evaluate(run, i, verdict))
        tally.add_run(run, verdicts)
    report = tally.report()
    if include_cases:
        report["cases"] = cases
    return report


def load_detector(spec: str) -> Detector:
    """Load ``module:attribute``. A class is instantiated with no arguments."""
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        raise ValueError("detector must be given as module:attribute")
    obj = getattr(importlib.import_module(module_name), attr)
    if isinstance(obj, type):
        obj = obj()
    if not callable(obj):
        raise TypeError(f"{spec} is not callable")
    return cast(Detector, obj)


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            cwd=Path(__file__).resolve().parent,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return out.stdout.strip()


def run_manifest(dataset: Path, split: str, detector: str, started: datetime) -> dict[str, Any]:
    manifest_bytes = (dataset / "MANIFEST.json").read_bytes()
    seed = json.loads(manifest_bytes)["seed"]
    return {
        "commit": _git_commit(),
        "detector": detector,
        "split": split,
        "dataset_manifest_sha256": "sha256:" + hashlib.sha256(manifest_bytes).hexdigest(),
        "seed": seed,
        "python": platform.python_version(),
        "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ended_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a detector over the drift dataset.")
    parser.add_argument("--detector", required=True, help="module:attribute")
    parser.add_argument("--split", choices=SPLITS, default="dev")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--out", type=Path, help="write the JSON report here")
    parser.add_argument("--cases", action="store_true", help="include one case per post")
    args = parser.parse_args(argv)
    started = datetime.now(UTC)
    report = evaluate(
        load_detector(args.detector), load_split(args.dataset, args.split), include_cases=args.cases
    )
    report["manifest"] = run_manifest(args.dataset, args.split, args.detector, started)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
