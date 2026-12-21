"""Hook shim latency: process start to answer, against a warm in-process daemon.

The target is p95 at or below 50 ms (decision.md section 8); it is a target, not a gate in
CI, because CI machines vary. This test fails only if p95 exceeds the policy-hook total
timeout (1,500 ms), past which the shim would deny on its own. With
``KREWKAL_RECORD_BENCH=1`` the measured figures are written to
``proof/benchmarks/shim-latency-<platform>.json``.
"""

from __future__ import annotations

import json
import os
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path

from krewkal.connectors.shim.main import BUDGET_MS, POLICY_TIMEOUT_S
from krewkal.core.seams import MemoryRecordSink
from tests.presence.presence_helpers import ROOT, Env, dispatch, make_daemon, serving, write_task

CALLS = int(os.environ.get("KREWKAL_BENCH_CALLS", "60"))


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, round(pct / 100 * len(ordered)) - 1))
    return ordered[index]


def _measure(env: Env, payload: bytes, calls: int) -> list[float]:
    cmd = [
        sys.executable,
        "-I",
        "-m",
        "krewkal.connectors.shim",
        "claude_code",
        "PreToolUse",
        "--home",
        str(env.kk_home.root),
        "--path",
        "policy",
    ]
    times = []
    for _ in range(calls):
        started = time.perf_counter()
        proc = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            env=env.environ(),
            cwd=env.workspace,
            check=False,
        )
        times.append((time.perf_counter() - started) * 1000)
        assert proc.returncode == 0, proc.stderr
    return times


def test_shim_latency_budget(env: Env) -> None:
    write_task(env)
    daemon = make_daemon(env)
    payload = json.dumps(
        {
            "session_id": "bench",
            "cwd": str(env.workspace),
            "tool_name": "Bash",
            "tool_input": {"command": "npm test"},
        }
    ).encode()
    with serving(daemon, env.workspace):
        dispatch(
            daemon,
            "run.start",
            {
                "workspace": str(env.workspace),
                "task_path": "tasks/build.code-task.md",
                "client": {"kind": "cli", "version": "bench"},
            },
            "admin",
            None,
        )
        _measure(env, payload, 3)  # warm the file cache
        times = _measure(env, payload, CALLS)
    assert isinstance(daemon.records, MemoryRecordSink)
    engine_us = [d["attrs"]["krewkal.latency_us"] for d in daemon.records.of_type("decision")]
    p50, p95 = _percentile(times, 50), _percentile(times, 95)
    result = {
        "benchmark": "hook shim, process start to answer, warm daemon",
        "method": (
            "python -I -m krewkal.connectors.shim claude_code PreToolUse, policy path, "
            "one subprocess per call, daemon in the test process"
        ),
        "calls": CALLS,
        "p50_ms": round(p50, 2),
        "p95_ms": round(p95, 2),
        "max_ms": round(max(times), 2),
        "mean_ms": round(statistics.fmean(times), 2),
        "engine_p95_us": _percentile([float(u) for u in engine_us], 95),
        "target_p95_ms": BUDGET_MS,
        "within_target": p95 <= BUDGET_MS,
        "platform": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if os.environ.get("KREWKAL_RECORD_BENCH") == "1":
        out = ROOT / "proof" / "benchmarks" / f"shim-latency-{sys.platform}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="ascii")
    print(json.dumps(result))
    assert p95 < POLICY_TIMEOUT_S * 1000
    assert Path(sys.executable).exists()
