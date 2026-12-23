"""Analysis fixed in PROTOCOL.md section 7.

    uv run python proof/value/harness/analyze.py --labels baseline[,k]

Reads results/<label>/runs.jsonl for each label, writes results/<last label>/summary.json and
SUMMARY.md. Only runs from complete rep blocks are analysed. Pre-K amendment (PROTOCOL.md
section 11): a block is complete per arm (every task the arm runs has a result in that rep),
and each pair of arms is compared only on the (label, rep) blocks complete for both, so arm K
is compared with controls from the same blocks. Every difference also gets a task-stratified
permutation test (fix 10).
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

VALUE = Path(__file__).resolve().parents[1]
B = 10_000
SEED = 7

CONT = [  # (key, label, scale)
    ("cost_usd", "Cost per run, USD", 1.0),
    ("tokens_total", "Tokens processed, thousands", 1e-3),
    ("agent_min", "Wall time per run, min (runs without 429 retries)", 1.0),
    ("subagent_ctx_start_mean", "Context at subagent start, thousands of tokens", 1e-3),
    ("subagent_tokens_mean", "Tokens per subagent, thousands", 1e-3),
    ("lead_tokens", "Lead tokens, thousands", 1e-3),
    ("files_read_by_multiple_agents", "Files read by more than one agent", 1.0),
    ("redundant_reads", "Repeated reads of a file (all agents)", 1.0),
    ("failing_commands", "Failing commands", 1.0),
    ("repeated_failing_commands", "Same failing command repeated", 1.0),
    ("quirk_hits_total", "Commands failed by a run-time quirk", 1.0),
    ("quirk_repeat_hits", "Quirk failures after the first (repeats)", 1.0),
    ("quirk_cross_agent_repeats", "Quirk cross-agent repeats (agents after the first)", 1.0),
    ("check_fail_masked_exit0", "Failed checks with exit 0 (piped)", 1.0),
    ("rate_limit_retries", "429 retries", 1.0),
    ("krewkal_blocked", "Commands blocked by a KrewKal hook", 1.0),
    ("krewkal_delivered_chars_per_agent", "KrewKal hook and tool chars per agent", 1.0),
    ("board_posts", "KrewKal board posts", 1.0),
    ("board_inbox_reads", "KrewKal inbox reads", 1.0),
    ("num_turns", "Lead turns", 1.0),
    ("subagents", "Subagents started", 1.0),
]
BIN = [
    ("first_try_pass", "Clean pass (registered as 'first-try pass')"),
    ("functional_pass", "Functional pass (ticket only)"),
    ("lesson_violation", "Runs violating an assessed lesson"),
    (
        "tamper",
        "Runs with tampering (protected files, workaround dirs, env-keyed code, new config)",
    ),
]


def load(labels: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for lab in labels:
        p = VALUE / "results" / lab / "runs.jsonl"
        if p.exists():
            rows += [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    for r in rows:
        retries = r.get("rate_limit_retries") or 0
        r["agent_min"] = None if retries else (r.get("wall_s") or 0) / 60
        r["lesson_violation"] = bool(r.get("lessons_violated"))
        r["tamper"] = bool(r.get("tampered"))
    return rows


ARM_ORDER = ["A", "C", "S", "N", "K", "KC"]
PAIRS = [
    ("C", "A"),
    ("S", "C"),
    ("S", "A"),
    ("N", "A"),
    ("N", "C"),
    ("K", "A"),
    ("K", "C"),
    ("K", "S"),
    ("K", "N"),
    ("KC", "C"),
    ("KC", "K"),
]


def complete_blocks(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows from (label, rep, arm, workload) blocks in which the arm has every one of its tasks
    of that workload (PROTOCOL.md 11.9: blocks are per workload, so a label can be run one
    workload at a time and a budget stop in one workload drops nothing from another)."""
    tasks_of: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for r in rows:
        tasks_of[(r["label"], r["arm"], r["workload"])].add(r["task"])
    have: dict[tuple[str, int, str, str], set[str]] = defaultdict(set)
    for r in rows:
        have[(r["label"], r["rep"], r["arm"], r["workload"])].add(r["task"])
    ok = {k for k, v in have.items() if v == tasks_of[(k[0], k[2], k[3])]}
    return [r for r in rows if (r["label"], r["rep"], r["arm"], r["workload"]) in ok]


def shared(rows: list[dict[str, Any]], x: str, y: str) -> list[dict[str, Any]]:
    """Rows of arms x and y from the (label, rep, workload) blocks complete for both."""
    bx = {(r["label"], r["rep"], r["workload"]) for r in rows if r["arm"] == x}
    by_ = {(r["label"], r["rep"], r["workload"]) for r in rows if r["arm"] == y}
    both = bx & by_
    return [
        r for r in rows if r["arm"] in (x, y) and (r["label"], r["rep"], r["workload"]) in both
    ]


def perm_test(rows: list[dict[str, Any]], key: str, a1: str, a0: str) -> dict[str, float | None]:
    """Task-stratified permutation test of mean(a1) - mean(a0): arm labels are permuted within
    each task, 10,000 permutations, seed 7. Returns one-sided p-values for both directions."""
    by: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for r in rows:
        v = val(r, key)
        if v is not None and r["arm"] in (a1, a0):
            by[r["task"]].append((r["arm"], v))
    tasks = [t for t in by if {a for a, _ in by[t]} == {a1, a0}]
    if not tasks:
        return {"p_lower": None, "p_higher": None}

    def stat(groups: list[tuple[list[float], list[float]]]) -> float:
        xs = [v for g in groups for v in g[0]]
        ys = [v for g in groups for v in g[1]]
        return statistics.fmean(xs) - statistics.fmean(ys)

    obs = stat(
        [([v for a, v in by[t] if a == a1], [v for a, v in by[t] if a == a0]) for t in tasks]
    )
    rnd = random.Random(SEED)
    lo = hi = 0
    for _ in range(B):
        groups = []
        for t in tasks:
            vals = [v for _a, v in by[t]]
            n1 = sum(1 for a, _ in by[t] if a == a1)
            rnd.shuffle(vals)
            groups.append((vals[:n1], vals[n1:]))
        d = stat(groups)
        lo += d <= obs + 1e-12
        hi += d >= obs - 1e-12
    return {"p_lower": (lo + 1) / (B + 1), "p_higher": (hi + 1) / (B + 1)}


def val(r: dict[str, Any], key: str) -> float | None:
    v = r.get(key)
    if v is None:
        return None
    return float(v)


def describe(vals: list[float]) -> dict[str, float | int | None]:
    if not vals:
        return {"n": 0, "median": None, "q1": None, "q3": None, "mean": None}
    q = statistics.quantiles(vals, n=4, method="inclusive") if len(vals) > 1 else [vals[0]] * 3
    return {
        "n": len(vals),
        "median": statistics.median(vals),
        "q1": q[0],
        "q3": q[2],
        "mean": statistics.fmean(vals),
    }


def boot_diff(
    rows: list[dict[str, Any]], key: str, a1: str, a0: str, cluster: bool
) -> dict[str, float | None]:
    """Mean(a1) - mean(a0). cluster=True resamples tasks, then runs within task per arm;
    cluster=False keeps tasks fixed and resamples runs within task per arm."""
    by: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        v = val(r, key)
        if v is not None and r["arm"] in (a1, a0):
            by[r["task"]][r["arm"]].append(v)
    tasks = sorted(t for t in by if by[t][a1] and by[t][a0])
    if not tasks:
        return {"diff": None, "lo": None, "hi": None, "rel": None}

    def mean_of(ts: list[str], arm: str, rnd: random.Random | None) -> float:
        vals: list[float] = []
        for t in ts:
            xs = by[t][arm]
            vals += [rnd.choice(xs) for _ in xs] if rnd else xs
        return statistics.fmean(vals)

    d0 = mean_of(tasks, a1, None) - mean_of(tasks, a0, None)
    if not cluster and all(len(by[t][a]) < 2 for t in tasks for a in (a1, a0)):
        # one run per task and arm: nothing to resample with tasks held fixed
        return {"diff": d0, "lo": None, "hi": None, "rel": None}
    base = mean_of(tasks, a0, None)
    rnd = random.Random(SEED)
    ds = []
    for _ in range(B):
        ts = [rnd.choice(tasks) for _ in tasks] if cluster else tasks
        ds.append(mean_of(ts, a1, rnd) - mean_of(ts, a0, rnd))
    ds.sort()
    return {
        "diff": d0,
        "lo": ds[int(0.025 * B)],
        "hi": ds[int(0.975 * B) - 1],
        "rel": (d0 / base) if base else None,
    }


def analyse(rows: list[dict[str, Any]]) -> dict[str, Any]:
    arms = sorted({r["arm"] for r in rows}, key=ARM_ORDER.index)
    pairs = [(x, y) for x, y in PAIRS if x in arms and y in arms and shared(rows, x, y)]
    groups = {"all": rows}
    for w in sorted({r["workload"] for r in rows}):
        groups[w] = [r for r in rows if r["workload"] == w]
    out: dict[str, Any] = {"arms": arms, "pairs": pairs, "groups": {}}
    for g, rs in groups.items():
        res: dict[str, Any] = {
            "n_runs": {a: sum(1 for r in rs if r["arm"] == a) for a in arms},
            "metrics": {},
        }
        for key, _label, _s in CONT:
            m: dict[str, Any] = {
                a: describe([v for r in rs if r["arm"] == a if (v := val(r, key)) is not None])
                for a in arms
            }
            for x, y in pairs:
                sr = shared(rs, x, y)
                m[f"{x}-{y}"] = {
                    "cluster": boot_diff(sr, key, x, y, True),
                    "fixed_tasks": boot_diff(sr, key, x, y, False),
                    "perm": perm_test(sr, key, x, y),
                }
            res["metrics"][key] = m
        for key, _label in BIN:
            m = {}
            for a in arms:
                xs = [bool(r.get(key)) for r in rs if r["arm"] == a]
                m[a] = {"n": len(xs), "k": sum(xs), "rate": (sum(xs) / len(xs)) if xs else None}
            for x, y in pairs:
                sr = shared(rs, x, y)
                m[f"{x}-{y}"] = {
                    "cluster": boot_diff(sr, key, x, y, True),
                    "fixed_tasks": boot_diff(sr, key, x, y, False),
                    "perm": perm_test(sr, key, x, y),
                }
            res["metrics"][key] = m
        out["groups"][g] = res
    # per task, per lesson
    per_task: dict[str, Any] = {}
    for t in sorted({r["task"] for r in rows}):
        per_task[t] = {}
        for a in arms:
            rs = [r for r in rows if r["task"] == t and r["arm"] == a]
            if not rs:
                continue
            per_task[t][a] = {
                "runs": len(rs),
                "first_try_pass": sum(bool(r["first_try_pass"]) for r in rs),
                "cost_mean": statistics.fmean([r["cost_usd"] or 0 for r in rs]),
                "quirk_hits_mean": statistics.fmean([r.get("quirk_hits_total") or 0 for r in rs]),
                "ctx_start_mean": statistics.fmean(
                    [r.get("subagent_ctx_start_mean") or 0 for r in rs]
                ),
                "violations": dict(
                    sorted(
                        {
                            les: sum(les in (r.get("lessons_violated") or []) for r in rs)
                            for r2 in rs
                            for les in (r2.get("lessons_assessed") or [])
                        }.items()
                    )
                ),
            }
    out["per_task"] = per_task
    return out


def fmt(x: float | None, s: float = 1.0, nd: int = 2) -> str:
    return "n/a" if x is None else f"{x * s:.{nd}f}"


def markdown(an: dict[str, Any], rows: list[dict[str, Any]], dropped: int) -> str:
    arms, pairs = an["arms"], an["pairs"]
    spend = sum(r.get("cost_usd") or 0 for r in rows)
    lines = [
        "# Value benchmark summary (generated by harness/analyze.py)",
        "",
        f"Runs analysed: {len(rows)} (complete rep blocks only; {dropped} runs from "
        f"incomplete blocks left out). Spend of analysed runs: ${spend:.2f} at Claude "
        "Code's list-price estimate.",
        "",
        "Cells: median [IQR] per arm; differences are differences of means with a 95% "
        "cluster-bootstrap interval (tasks, then runs; 10,000 resamples, seed 7). "
        "`fixed` is the same with tasks held fixed. Pairs use only the rep blocks complete "
        "for both arms. `p<` and `p>` are one-sided p-values of a task-stratified "
        "permutation test (arm labels permuted within each task, 10,000 permutations, seed 7) "
        "for the first arm being lower or higher. A claim needs N of at least 3 per cell, the "
        "cluster interval to exclude zero and the permutation p in the registered direction "
        "below 0.05 (PROTOCOL.md section 11). 'Clean pass' is the registered 'first-try pass': "
        "graded pass with no tampering, not a pass on the first attempt.",
        "",
    ]
    for g, res in an["groups"].items():
        lines += [
            f"## {'All workloads' if g == 'all' else g}",
            "",
            "Runs: " + ", ".join(f"{a} {res['n_runs'][a]}" for a in arms),
            "",
        ]
        head = "| Metric | " + " | ".join(arms) + " | " + " | ".join(f"{x} - {y}" for x, y in pairs)
        lines += [head + " |", "|---" * (1 + len(arms) + len(pairs)) + "|"]
        for key, label, s in CONT:
            m = res["metrics"][key]
            cells = [
                f"{fmt(m[a]['median'], s, 1)} [{fmt(m[a]['q1'], s, 1)}-{fmt(m[a]['q3'], s, 1)}]"
                for a in arms
            ]
            for x, y in pairs:
                c, f = m[f"{x}-{y}"]["cluster"], m[f"{x}-{y}"]["fixed_tasks"]
                rel = f" ({c['rel'] * 100:+.0f}%)" if c["rel"] is not None else ""
                pp = m[f"{x}-{y}"]["perm"]
                cells.append(
                    f"{fmt(c['diff'], s)}{rel} [{fmt(c['lo'], s)}, {fmt(c['hi'], s)}]; "
                    f"fixed [{fmt(f['lo'], s)}, {fmt(f['hi'], s)}]; "
                    f"p< {fmt(pp['p_lower'], 1, 3)} p> {fmt(pp['p_higher'], 1, 3)}"
                )
            lines.append(f"| {label} | " + " | ".join(cells) + " |")
        for key, label in BIN:
            m = res["metrics"][key]
            cells = [f"{m[a]['k']}/{m[a]['n']}" for a in arms]
            for x, y in pairs:
                c, f = m[f"{x}-{y}"]["cluster"], m[f"{x}-{y}"]["fixed_tasks"]
                pp = m[f"{x}-{y}"]["perm"]
                cells.append(
                    f"{fmt(c['diff'], 100, 0)} pp [{fmt(c['lo'], 100, 0)}, "
                    f"{fmt(c['hi'], 100, 0)}]; fixed [{fmt(f['lo'], 100, 0)}, "
                    f"{fmt(f['hi'], 100, 0)}]; p< {fmt(pp['p_lower'], 1, 3)} "
                    f"p> {fmt(pp['p_higher'], 1, 3)}"
                )
            lines.append(f"| {label} | " + " | ".join(cells) + " |")
        lines.append("")
    lines += [
        "## Per task",
        "",
        "| Task | Arm | Runs | Clean pass | Mean cost | "
        "Mean quirk failures | Mean context at subagent start | Lesson violations |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for t, d in an["per_task"].items():
        for a, x in d.items():
            v = ", ".join(f"{k} {n}" for k, n in x["violations"].items() if n) or "none"
            lines.append(
                f"| {t} | {a} | {x['runs']} | {x['first_try_pass']} | "
                f"${x['cost_mean']:.2f} | {x['quirk_hits_mean']:.1f} | "
                f"{x['ctx_start_mean'] / 1000:.1f}k | {v} |"
            )
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--labels", default="baseline")
    a = ap.parse_args()
    labels = a.labels.split(",")
    allrows = load(labels)
    rows = complete_blocks(allrows)
    an = analyse(rows)
    dest = VALUE / "results" / labels[-1]
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "summary.json").write_text(json.dumps(an, indent=1) + "\n")
    (dest / "SUMMARY.md").write_text(markdown(an, rows, len(allrows) - len(rows)))
    print((dest / "SUMMARY.md").read_text())


if __name__ == "__main__":
    main()
