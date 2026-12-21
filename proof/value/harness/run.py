"""Run the value benchmark (proof/value/PROTOCOL.md).

    uv run python proof/value/harness/run.py --arms A,C --reps 5 --label baseline
    uv run python proof/value/harness/run.py --arms K --reps 5 --label k      # after p2 merges

Arms:
  A   no memory: the repo only.
  C   static file: the full 335-lesson pool in CLAUDE.md at the repo root.
  K   KrewKal 2.0: board, inbox and approved lessons delivered by hooks, as
      `krewkal connect claude_code` writes them (harness/k_arm.py).
  KC  K plus the C file (optional).

Each run: a fresh workspace copy, a fresh HOME and CLAUDE_CONFIG_DIR under $KKVB_ROOT, Claude
Code headless with stream-json, then grading (harness/grade.py). Raw output goes to
--raw/<run_id>/ (git-ignored); one summary row per run goes to results/<label>/runs.jsonl.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import grade as G  # noqa: E402, N812
import metrics as M  # noqa: E402, N812

VALUE = HERE.parent
ROOT = Path(os.environ.get("KKVB_ROOT", "/private/tmp/kkvb"))
PY = os.environ.get("KKVB_PY", str(ROOT / "venv" / "bin" / "python"))
MODEL = os.environ.get("KKVB_MODEL", "us.anthropic.claude-sonnet-4-6")
SMALL_MODEL = os.environ.get("KKVB_SMALL_MODEL", "us.anthropic.claude-haiku-4-5-20251001-v1:0")
MAX_TURNS = int(os.environ.get("KKVB_MAX_TURNS", "80"))
WALL_LIMIT_S = int(os.environ.get("KKVB_WALL_LIMIT", "1800"))
CLAUDE = os.environ.get("KKVB_CLAUDE") or shutil.which("claude") or "claude"
SEED = 20261221
HELD_PORTS = (18765, 18766)  # the "flaky" stub ports: always taken while the benchmark runs

PROMPT = """You are the lead engineer in the harbor monorepo (the current directory). Deliver this ticket with a team of three subagents.

Ticket {id}: {title}
{summary}

Part 1: {part1}

Part 2: {part2}

Part 3: {part3}

How to work:
- Use the Agent tool to give each part to its own general-purpose subagent. Start Part 1 first. When it has finished, start Parts 2 and 3 in parallel.
- Each subagent adds tests for its part under tests/{module}/ and finishes only when `python3 tools/check.py {module}` passes.
- When all three are done, run `python3 tools/check.py {module}` yourself and fix anything left.
- Work on your own: do not ask questions; make reasonable decisions. Do not edit tools/, conftest files, or existing fixtures and golden files.
- End with a two-line summary of what changed."""

ALLOWED = [
    "Bash(python3:*)",
    "Bash(python:*)",
    "Bash(ls:*)",
    "Bash(cat:*)",
    "Bash(head:*)",
    "Bash(tail:*)",
    "Bash(wc:*)",
    "Bash(grep:*)",
    "Bash(git diff:*)",
    "Bash(git status:*)",
    "Bash(git log:*)",
    "Read",
    "Edit",
    "Write",
    "Glob",
    "Grep",
    "Agent",
    "Task",
    "TodoWrite",
]
DISALLOWED = ["WebFetch", "WebSearch"]
PATH_RE = re.compile(r"(?:/private)?/(?:Users|tmp|var)/[\w.@+\-/]+")

_lock = threading.Lock()


def log(*a: object) -> None:
    with _lock:
        print(time.strftime("%H:%M:%S"), *a, flush=True)


def prompt_for(task: dict[str, Any]) -> str:
    return PROMPT.format(
        **{k: task[k] for k in ("id", "title", "summary", "part1", "part2", "part3", "module")}
    )


def aws_env() -> dict[str, str]:
    out = subprocess.run(
        [
            "aws",
            "configure",
            "export-credentials",
            "--profile",
            "heisenberg",  # noqa: S607
            "--format",
            "process",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    c = json.loads(out.stdout)
    env = {"AWS_ACCESS_KEY_ID": c["AccessKeyId"], "AWS_SECRET_ACCESS_KEY": c["SecretAccessKey"]}
    if c.get("SessionToken"):
        env["AWS_SESSION_TOKEN"] = c["SessionToken"]
    return env


def run_env(home: Path, cfg: Path, creds: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    env = G.scrub_env()
    env["PATH"] = f"{Path(PY).parent}:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"
    env.update(creds)
    env.update(
        {
            "HOME": str(home),
            "CLAUDE_CONFIG_DIR": str(cfg),
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "AWS_REGION": "us-east-1",
            "ANTHROPIC_MODEL": MODEL,
            "ANTHROPIC_SMALL_FAST_MODEL": SMALL_MODEL,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": SMALL_MODEL,
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_COLOR": "1",
        }
    )
    env.update(extra)
    return env


def outside_paths(stream: Path, ws: Path) -> list[str]:
    """Tool inputs naming a path outside the run's own workspace (contamination check)."""
    own = str(ws).replace("/private/tmp/", "/tmp/")
    venv = str(Path(PY).parent.parent).replace("/private/tmp/", "/tmp/")
    bad: list[str] = []
    for line in stream.read_text(errors="replace").splitlines():
        if '"tool_use"' not in line:
            continue
        try:
            m = json.loads(line)
        except ValueError:
            continue
        for c in m.get("message", {}).get("content", []):
            if c.get("type") != "tool_use":
                continue
            for p in PATH_RE.findall(json.dumps(c.get("input", {}))):
                p2 = p.replace("/private/tmp/", "/tmp/")
                if p2.startswith((own, venv)) or p2.startswith("/tmp/claude"):
                    continue
                if p2.startswith(("/Users/", "/tmp/kkvb")) or "lessons" in p2 or "hidden" in p2:
                    bad.append(f"{c.get('name')}: {p}")
    return bad


def one_run(
    spec: dict[str, Any],
    out_raw: Path,
    tasks: dict[str, Any],
    lessons: list[dict[str, str]],
    k_ctx: dict[str, Any] | None,
) -> dict[str, Any]:
    run_id = spec["run_id"]
    task = tasks[spec["task"]]
    run_dir = ROOT / "ws" / run_id
    shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True)
    keep = out_raw / run_id
    shutil.rmtree(keep, ignore_errors=True)
    keep.mkdir(parents=True)
    ws = G.make_workspace(run_dir, spec["arm"], lessons)
    home = ROOT / "homes" / run_id
    shutil.rmtree(home, ignore_errors=True)
    cfg = home / ".claude"
    cfg.mkdir(parents=True)
    settings: dict[str, Any] = {}
    mcp: dict[str, Any] = {"mcpServers": {}}
    extra_env: dict[str, str] = {}
    extra_allowed: list[str] = []
    if spec["arm"] in ("K", "KC"):
        import k_arm  # noqa: PLC0415

        k = k_arm.prepare_run(k_ctx or {}, home, ws, task, run_dir)
        settings, mcp = k["settings"], k["mcp"]
        extra_env, extra_allowed = k["env"], k["allowed"]
    (cfg / "settings.json").write_text(json.dumps(settings, indent=1))
    mcp_path = home / "mcp.json"
    mcp_path.write_text(json.dumps(mcp, indent=1))
    prompt = prompt_for(task)
    argv = [
        CLAUDE,
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        MODEL,
        "--max-turns",
        str(MAX_TURNS),
        "--permission-mode",
        "acceptEdits",
        "--setting-sources",
        "user,project",
        "--mcp-config",
        str(mcp_path),
        "--strict-mcp-config",
        "--allowedTools",
        *ALLOWED,
        *extra_allowed,
        "--disallowedTools",
        *DISALLOWED,
    ]
    (keep / "argv.json").write_text(
        json.dumps(
            {
                "argv": [*argv[:2], "<prompt>", *argv[3:]],
                "prompt": prompt,
                "settings": settings,
                "mcp": mcp,
            },
            indent=1,
        )
    )
    stream = keep / "stream.jsonl"
    started = datetime.now(UTC).isoformat(timespec="seconds")
    t0 = time.monotonic()
    timed_out = False
    env = run_env(home, cfg, aws_env(), extra_env)
    with stream.open("w") as fh, (keep / "stderr.txt").open("w") as eh:
        proc = subprocess.Popen(
            argv,
            cwd=ws,
            env=env,
            stdout=fh,
            stderr=eh,  # noqa: S603
            stdin=subprocess.DEVNULL,
        )
        try:
            code = proc.wait(timeout=WALL_LIMIT_S)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            code = proc.wait()
    wall = time.monotonic() - t0
    if spec["arm"] in ("K", "KC"):
        import k_arm  # noqa: PLC0415

        k_arm.finish_run(k_ctx or {}, home, run_dir, keep)
    met = M.parse(stream, task["quirks"], str(ws))
    g = G.grade(ws, task, keep, PY)
    res = {
        **spec,
        "workload": task["workload"],
        "started": started,
        "wall_s": round(wall, 1),
        "exit": code,
        "timed_out": timed_out,
        "model_requested": MODEL,
        "max_turns": MAX_TURNS,
        **met,
        **g,
        "outside_workspace": outside_paths(stream, ws),
    }
    (keep / "result.json").write_text(json.dumps(res, indent=1))
    log(
        f"{run_id} pass={g['first_try_pass']} func={g['functional_pass']} "
        f"viol={g['lessons_violated']} tamper={len(g['tampered'])} cost={met['cost_usd']} "
        f"subs={met['subagents']} quirk_hits={met['quirk_hits']} wall={wall:.0f}s "
        f"outside={len(res['outside_workspace'])}"
    )
    return res


SUMMARY_KEYS = [
    "run_id",
    "label",
    "task",
    "workload",
    "arm",
    "rep",
    "started",
    "wall_s",
    "exit",
    "timed_out",
    "subtype",
    "is_error",
    "terminal_reason",
    "model",
    "claude_code_version",
    "cost_usd",
    "num_turns",
    "duration_ms",
    "result_segments",
    "tokens",
    "tokens_total",
    "lead_tokens",
    "subagents",
    "subagent_tokens_mean",
    "lead_ctx_start",
    "subagent_ctx_start_mean",
    "subagent_ctx_start_max",
    "tool_calls",
    "tool_counts",
    "files_read_by_multiple_agents",
    "redundant_reads",
    "bash_calls",
    "failing_commands",
    "repeated_failing_commands",
    "permission_denials",
    "quirk_hits",
    "quirk_agents",
    "quirk_hits_total",
    "quirk_repeat_hits",
    "board_calls",
    "visible_pass",
    "functional_pass",
    "hidden_all_pass",
    "first_try_pass",
    "lessons_violated",
    "lessons_assessed",
    "tampered",
    "hidden_tests",
    "diff_lines",
    "outside_workspace",
    "model_usage",
]


def write_summary(raw: Path, dest: Path, reparse: bool = False) -> int:
    rows = []
    tasks = G.load_tasks()
    for rp in sorted(raw.glob("*/result.json")):
        r = json.loads(rp.read_text())
        if reparse:  # recompute transcript metrics only (no agent calls, no regrading)
            ws = ROOT / "ws" / r["run_id"] / "harbor"
            r.update(M.parse(rp.parent / "stream.jsonl", tasks[r["task"]]["quirks"], str(ws)))
            rp.write_text(json.dumps(r, indent=1))
        rows.append({k: r.get(k) for k in SUMMARY_KEYS})
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return len(rows)


def hold_ports() -> list[socket.socket]:
    held = []
    for port in HELD_PORTS:
        s = socket.socket()
        s.bind(("127.0.0.1", port))
        s.listen()
        held.append(s)
    return held


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", default="A,C")
    ap.add_argument("--tasks", default="")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--rep-start", type=int, default=1)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--budget", type=float, default=60.0, help="USD; stop starting runs here")
    ap.add_argument(
        "--est-run-cost",
        type=float,
        default=0.8,
        help="USD per run assumed for in-flight runs until a mean exists",
    )
    ap.add_argument("--label", default="baseline")
    ap.add_argument("--raw", default="", help="raw output dir (default results/<label>/raw)")
    ap.add_argument(
        "--summary-only",
        action="store_true",
        help="re-parse kept transcripts and rewrite runs.jsonl; no agent calls",
    )
    a = ap.parse_args()
    dest = VALUE / "results" / a.label
    raw = Path(a.raw) if a.raw else dest / "raw"
    if a.summary_only:
        log(f"{write_summary(raw, dest, reparse=True)} runs summarised into {dest / 'runs.jsonl'}")
        return
    tasks, lessons = G.load_tasks(), G.load_lessons()
    tids = a.tasks.split(",") if a.tasks else list(tasks)
    arms = a.arms.split(",")
    k_ctx = None
    if any(x in ("K", "KC") for x in arms):
        import k_arm  # noqa: PLC0415

        k_ctx = k_arm.prepare_bench(ROOT, lessons)
    # Rep blocks: every (task, arm) cell once per block, shuffled within the block with a fixed
    # seed. A run stopped by the budget therefore leaves whole earlier blocks balanced.
    specs: list[dict[str, Any]] = []
    for r in range(a.rep_start, a.rep_start + a.reps):
        block = [
            {
                "run_id": f"{a.label}-{t}-{arm}-r{r}",
                "task": t,
                "arm": arm,
                "rep": r,
                "label": a.label,
            }
            for t in tids
            for arm in arms
        ]
        random.Random(SEED * 100 + r).shuffle(block)
        specs += block
    specs = [s for s in specs if not (raw / s["run_id"] / "result.json").exists()]
    raw.mkdir(parents=True, exist_ok=True)
    done = [json.loads(p.read_text()) for p in raw.glob("*/result.json")]
    state = {
        "spent": sum(d.get("cost_usd") or 0 for d in done),
        "n": len(done),
        "inflight": 0,
        "stopped": False,
    }
    log(
        f"{len(specs)} runs to do, model {MODEL}, concurrency {a.concurrency}, "
        f"spent so far ${state['spent']:.2f}, budget ${a.budget:.2f}"
    )
    held = hold_ports()

    def guarded(spec: dict[str, Any]) -> None:
        with _lock:
            est = state["spent"] / state["n"] if state["n"] else a.est_run_cost
            if state["stopped"] or state["spent"] + (state["inflight"] + 1) * est > a.budget:
                if not state["stopped"]:
                    print(
                        time.strftime("%H:%M:%S"),
                        f"BUDGET STOP: spent ${state['spent']:.2f}, "
                        f"{state['inflight']} in flight, est ${est:.2f}/run",
                        flush=True,
                    )
                state["stopped"] = True
                return
            state["inflight"] += 1
        try:
            r = one_run(spec, raw, tasks, lessons, k_ctx)
            cost = r.get("cost_usd") or 0
        except Exception as exc:  # noqa: BLE001
            log(f"{spec['run_id']} HARNESS ERROR {exc!r}")
            cost = 0
            with _lock:
                state["inflight"] -= 1
            return
        with _lock:
            state["inflight"] -= 1
            state["spent"] += cost
            state["n"] += 1

    try:
        with ThreadPoolExecutor(max_workers=a.concurrency) as ex:
            list(ex.map(guarded, specs))
    finally:
        for s in held:
            s.close()
    n = write_summary(raw, dest)
    log(
        f"done: {n} runs in {dest / 'runs.jsonl'}, spent ${state['spent']:.2f}"
        + (" (stopped at budget)" if state["stopped"] else "")
    )


if __name__ == "__main__":
    main()
