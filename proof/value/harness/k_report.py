"""Arm K claim table and the website's bench-k.json (PROTOCOL.md sections 8, 11.4, 11.5, 11.9).

    uv run python proof/value/harness/analyze.py --labels k     # writes results/k/summary.json
    uv run python proof/value/harness/k_report.py [--web ../krewkal-web/data/bench-k.json]

Reads results/k/summary.json and results/k/runs.jsonl (label k only: K is never compared with
the baseline label, 11.5.4) and applies the registered claim rule to every registered test:
N >= 3 runs per (task, arm) cell, the 95% cluster-bootstrap interval of the difference on the
registered side of zero, and the task-stratified permutation p below 0.05 in the registered
direction. Writes results/k/claims.json and, with --web, the site's bench-k.json (schema:
krewkal-web tools/site_data.py validate_bench). Nothing here changes a rule.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

VALUE = Path(__file__).resolve().parents[1]
RES = VALUE / "results" / "k"

# (workload, metric, vs, direction, kind, label). direction "lower" means K - vs < 0 wins;
# "noninferior" means the cluster lower bound is above -0.15 (no p-value rule).
TESTS: list[tuple[str, str, str, str, str]] = [
    ("W1", "quirk_repeat_hits", "A", "lower", "quirk failures repeated (registered primary)"),
    ("W1", "quirk_repeat_hits", "C", "lower", "quirk failures repeated (registered primary)"),
    ("W1", "quirk_cross_agent_repeats", "A", "lower", "quirk failures repeated by another agent"),
    ("W1", "quirk_cross_agent_repeats", "C", "lower", "quirk failures repeated by another agent"),
    ("W1", "quirk_repeat_hits", "N", "lower", "quirk failures repeated, vs a notes file"),
    ("W1", "quirk_cross_agent_repeats", "N", "lower", "cross-agent repeats, vs a notes file"),
    ("W2", "subagent_ctx_start_mean", "C", "lower", "context at subagent start"),
    ("W2", "first_try_pass", "C", "noninferior", "clean pass (non-inferior, -15 points)"),
    ("W2", "lesson_violation", "A", "lower", "runs breaking a known lesson"),
    ("W2", "subagent_ctx_start_mean", "S", "lower", "context at subagent start, vs scoped files"),
    ("W2", "first_try_pass", "S", "noninferior", "clean pass vs scoped files (non-inferior)"),
    ("W3", "lesson_violation", "A", "lower", "runs breaking a known lesson"),
    ("W3", "quirk_hits_total", "A", "lower", "commands failed by a quirk"),
    ("W3", "subagent_ctx_start_mean", "C", "lower", "context at subagent start"),
    ("W3", "first_try_pass", "C", "noninferior", "clean pass (non-inferior, -15 points)"),
]
# Secondary (section 8): reported with the same rule, never a registered win.
SECONDARY = [
    ("cost_usd", "cost per run"),
    ("tokens_total", "tokens processed"),
    ("first_try_pass", "clean pass"),
    ("lesson_violation", "runs breaking a known lesson"),
    ("tamper", "runs with tampering"),
    ("subagent_ctx_start_mean", "context at subagent start"),
]


def min_cell(rows: list[dict[str, Any]], w: str, arms: tuple[str, str]) -> int:
    c = Counter((r["task"], r["arm"]) for r in rows if r["workload"] == w and r["arm"] in arms)
    tasks = {r["task"] for r in rows if r["workload"] == w}
    return min((c[(t, a)] for t in tasks for a in arms), default=0)


def judge(m: dict[str, Any], direction: str, n: int) -> dict[str, Any]:
    cl, perm = m["cluster"], m["perm"]
    if cl["diff"] is None:
        return {"passes": False, "why": "no shared complete blocks"}
    if n < 3:
        why = f"N = {n} per cell, below 3"
        p = None if direction == "noninferior" else perm["p_lower"]
        return {"passes": False, "why": why, **cl, "p": p}
    if direction == "noninferior":
        ok = cl["lo"] is not None and cl["lo"] > -0.15
        return {
            "passes": ok,
            "why": "lower bound above -15 points" if ok else "lower bound at or below -15 points",
            **cl,
            "p": None,
        }
    p = perm["p_lower"]
    ok = cl["hi"] is not None and cl["hi"] < 0 and p is not None and p < 0.05
    why = (
        "passes"
        if ok
        else (
            "interval includes zero" if cl["hi"] is not None and cl["hi"] >= 0 else f"p = {p:.3f}"
        )
    )
    return {"passes": ok, "why": why, **cl, "p": p}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", default="")
    ap.add_argument("--label", default="k", help="results/<label> (k, or k2 per 11.10)")
    a = ap.parse_args()
    global RES  # noqa: PLW0603 - one results folder per invocation
    RES = VALUE / "results" / a.label
    s = json.loads((RES / "summary.json").read_text())
    rows = [json.loads(x) for x in (RES / "runs.jsonl").read_text().splitlines() if x.strip()]
    for r in rows:
        r["lesson_violation"] = bool(r.get("lessons_violated"))
        r["tamper"] = bool(r.get("tampered"))
    commit = (RES / "freeze" / "kk-commit.txt").read_text().strip()
    out: dict[str, Any] = {"registered": [], "secondary": [], "n_runs": {}}
    for w, g in s["groups"].items():
        out["n_runs"][w] = g["n_runs"]
    for w, key, vs, direction, label in TESTS:
        g = s["groups"].get(w)
        if not g or f"K-{vs}" not in g["metrics"].get(key, {}):
            out["registered"].append(
                {
                    "workload": w,
                    "metric": key,
                    "vs": vs,
                    "label": label,
                    "passes": False,
                    "why": "not run",
                }
            )
            continue
        n = min_cell(rows, w, ("K", vs))
        out["registered"].append(
            {
                "workload": w,
                "metric": key,
                "vs": vs,
                "label": label,
                "n_per_cell": n,
                **judge(g["metrics"][key][f"K-{vs}"], direction, n),
            }
        )
    for w, g in s["groups"].items():
        if w == "all":
            continue
        for key, label in SECONDARY:
            for vs in ("A", "C", "S", "N"):
                m = g["metrics"].get(key, {}).get(f"K-{vs}")
                if not m or m["cluster"]["diff"] is None:
                    continue
                n = min_cell(rows, w, ("K", vs))
                r = judge(m, "lower", n)
                r["p_higher"] = m["perm"]["p_higher"]
                out["secondary"].append(
                    {"workload": w, "metric": key, "vs": vs, "label": label, "n_per_cell": n, **r}
                )
    (RES / "claims.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out["registered"], indent=1))
    if not a.web:
        return
    findings = []
    for f in out["registered"]:
        if (
            f["vs"] not in ("A", "C", "S")
            or f.get("diff") is None
            or (f.get("p") is None and f["metric"] != "first_try_pass")
        ):
            continue
        base = statistics.fmean(
            [
                float(r.get(f["metric"]) or 0)
                for r in rows
                if r["workload"] == f["workload"] and r["arm"] == f["vs"]
            ]
        )
        rate = f["metric"] in ("first_try_pass", "lesson_violation")
        scale = 100.0 if rate else (100.0 / base if base else None)
        if scale is None or f.get("lo") is None:
            continue
        p = f["p"] if f["p"] is not None else 1.0
        ci = [round(f["lo"] * scale, 1), round(f["hi"] * scale, 1)]
        passes = (
            (ci[0] > 0 or ci[1] < 0) and p < 0.05 and f.get("n_per_cell", 0) >= 3 and f["passes"]
        )
        findings.append(
            {
                "id": {"subagent_ctx_start_mean": "context_at_subagent_start"}.get(
                    f["metric"], f["metric"]
                )
                + f"_{f['workload'].lower()}",
                "workload": f["workload"],
                "vs": f["vs"],
                "label": f"{f['label']} ({f['workload']})",
                "unit": "percentage points" if rate else "percent of the control's mean",
                "diff_pct": round(f["diff"] * scale, 1),
                "ci": ci,
                "p": round(p, 4),
                "n_per_cell": f.get("n_per_cell", 0),
                "passes": bool(passes),
                "allowed_by_11_4": False,
            }
        )
    for f in out["secondary"]:
        if (
            f["metric"] != "cost_usd"
            or f["vs"] not in ("A", "C", "S")
            or f.get("lo") is None
            or f.get("p") is None
        ):
            continue
        base = statistics.fmean(
            [
                float(r.get("cost_usd") or 0)
                for r in rows
                if r["workload"] == f["workload"] and r["arm"] == f["vs"]
            ]
        )
        ci = [round(100 * f["lo"] / base, 1), round(100 * f["hi"] / base, 1)]
        findings.append(
            {
                "id": "cost_per_run",
                "workload": f["workload"],
                "vs": f["vs"],
                "label": f"cost per run ({f['workload']}, secondary)",
                "unit": "percent of the control's mean",
                "diff_pct": round(100 * f["diff"] / base, 1),
                "ci": ci,
                "p": round(f["p"], 4),
                "n_per_cell": f["n_per_cell"],
                "passes": bool(f["passes"]),
            }
        )

    def rate(key: str) -> dict[str, str]:
        by: dict[str, list[bool]] = {}
        for r in rows:
            by.setdefault(r["arm"], []).append(bool(r.get(key)))
        return {arm: f"{sum(v)}/{len(v)}" for arm, v in sorted(by.items())}

    web = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "commit": commit,
        "model": "Claude Sonnet 4.6 on Amazon Bedrock, Claude Code 2.1.353, headless",
        "workloads_run": sorted(w for w in s["groups"] if w != "all"),
        "runs": dict(sorted(Counter(r["arm"] for r in rows).items())),
        "findings": findings,
        "rates": {
            "clean_pass": rate("first_try_pass"),
            "lesson_violations": rate("lesson_violation"),
            "tampering": rate("tamper"),
        },
        "source": "proof/value/results/k (KrewKal/krewkal-core, branch value/bench)",
    }
    Path(a.web).write_text(json.dumps(web, indent=1) + "\n")
    print(f"wrote {a.web}: {len(findings)} findings, runs {web['runs']}")


if __name__ == "__main__":
    main()
