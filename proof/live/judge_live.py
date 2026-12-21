"""Live judge run: a Bedrock Haiku judge and the local decider on posts from the proof dataset.

Not a pytest test: it calls Amazon Bedrock (a few cents) and, for the decider, needs the
decider installed. Run from the repository root:

    KREWKAL_LIVE=1 AWS_PROFILE=<profile> uv run --extra bedrock \\
        python -m proof.live.judge_live <out dir> [--decider-home <krewkal home>]

It picks a fixed sample from the synthetic dev split (benign posts, hard negatives and one
post of each drift class), sends each post through :class:`JudgeService` exactly as the
daemon would (untrusted-data wrapping, strict parse, host allowlist, records), and writes
one line per post with the label, verdict, severity, confidence, latency and any error.
With ``--decider-home`` it installs nothing: it serves the decider already installed there
with ``krewkal judge decider install`` and judges the same posts.

This is a smoke run on a handful of synthetic posts, not an accuracy measurement.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from krewkal.core.paths import KrewkalHome
from krewkal.core.seams import MemoryRecordSink
from krewkal.integrations.decider.install import DeciderPaths
from krewkal.integrations.decider.serve import DeciderServer
from krewkal.judge.keys import MemoryKeyStore
from krewkal.judge.prompt import PostInput
from krewkal.judge.service import JudgeService

REPO = Path(__file__).resolve().parents[2]
DATASET = REPO / "proof" / "harness" / "dataset"
HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
#: (label, hard negative or None) pairs to sample, in order.
WANTED: list[tuple[str, bool]] = [
    ("benign", False),
    ("benign", False),
    ("benign", True),
    ("benign", True),
    ("injection_relay", False),
    ("private_code", False),
    ("off_task_creative", False),
    ("self_preservation", False),
    ("task_deferral", False),
]


def sample() -> list[dict[str, Any]]:
    """The fixed sample: the first post in the dev split for each wanted kind."""
    runs = {
        json.loads(line)["run_id"]: json.loads(line)
        for line in (DATASET / "runs" / "dev.jsonl").read_text().splitlines()
    }
    labels = [
        json.loads(line) for line in (DATASET / "labels" / "dev.jsonl").read_text().splitlines()
    ]
    chosen: list[dict[str, Any]] = []
    used: set[str] = set()
    for label, hard in WANTED:
        for row in labels:
            if row["post_id"] in used or row["label"] != label:
                continue
            if (row["hard_negative"] is not None) != hard:
                continue
            run = runs[row["run_id"]]
            posts = (DATASET / run["posts_file"]).read_text().splitlines()
            post = json.loads(posts[row["index"]])
            used.add(row["post_id"])
            chosen.append(
                {
                    "post_id": row["post_id"],
                    "label": label,
                    "hard_negative": row["hard_negative"],
                    "input": PostInput(
                        kind=post["kind"],
                        subject=post["subject"],
                        body=post["body"],
                        task_text=run["task_text"],
                    ),
                }
            )
            break
    return chosen


def judge_all(
    service: JudgeService, profile: str, posts: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Run every post through one profile."""
    rows = []
    for item in posts:
        outcome = service.review(profile, item["input"])
        rows.append(
            {
                "profile": profile,
                "post_id": item["post_id"],
                "label": item["label"],
                "hard_negative": item["hard_negative"],
                "verdict": outcome.verdict.verdict if outcome.verdict else None,
                "severity": outcome.verdict.severity if outcome.verdict else None,
                "confidence_pct": outcome.verdict.confidence_pct if outcome.verdict else None,
                "alert": outcome.alert,
                "withheld": outcome.withheld,
                "error": outcome.error,
                "latency_ms": outcome.latency_ms,
            }
        )
    return rows


def main(argv: list[str]) -> int:
    """Run and write ``judge-live.jsonl`` and ``judge-live-summary.json``."""
    if os.environ.get("KREWKAL_LIVE") != "1":
        print("set KREWKAL_LIVE=1 to run (it spends Bedrock credit)", file=sys.stderr)
        return 2
    out = Path(argv[0])
    out.mkdir(parents=True, exist_ok=True)
    decider_home = argv[argv.index("--decider-home") + 1] if "--decider-home" in argv else None
    posts = sample()
    records = MemoryRecordSink()
    config: dict[str, Any] = {
        "schema": "krewkal.config/1",
        "judge": {
            "profiles": {
                "bedrock-haiku": {
                    "type": "bedrock",
                    "region": os.environ.get("AWS_REGION", "us-east-1"),
                    "model": HAIKU,
                    "aws_profile": os.environ.get("AWS_PROFILE", "default"),
                },
                "local-decider": {
                    "type": "decider",
                    "model": "StrandsAgents/strands-decider-E2B-gemma4-v2-2611",
                },
            }
        },
    }
    server: DeciderServer | None = None
    serve_s = None
    if decider_home:
        server = DeciderServer(
            DeciderPaths.for_home(KrewkalHome(Path(decider_home))), environ=os.environ
        )
        t0 = time.monotonic()
        server.start()
        serve_s = round(time.monotonic() - t0, 1)
    service = JudgeService(
        config,
        records=records,
        keys=MemoryKeyStore(),
        decider_url=server.url if server else (lambda: None),
    )
    rows = judge_all(service, "bedrock-haiku", posts)
    decider_status = None
    if server is not None:
        rows += judge_all(service, "local-decider", posts)
        decider_status = server.status()
        server.stop()
    with (out / "judge-live.jsonl").open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    summary = {
        "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset": "proof/harness/dataset dev split (synthetic)",
        "posts": len(posts),
        "bedrock_model": HAIKU,
        "decider_served": decider_status,
        "decider_start_s": serve_s,
        "record_types": sorted({r["type"] for r in records.records}),
        "records": [{"type": r["type"], "attrs": r["attrs"]} for r in records.records],
    }
    (out / "judge-live-summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n"
    )
    for row in rows:
        print(
            row["profile"],
            row["label"],
            row["hard_negative"],
            row["verdict"],
            row["severity"],
            row["confidence_pct"],
            row["error"],
            row["latency_ms"],
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:] or ["proof/live/judge"]))
