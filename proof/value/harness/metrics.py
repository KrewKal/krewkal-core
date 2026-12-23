"""Metrics from a Claude Code `--output-format stream-json --verbose` transcript.

Definitions are in PROTOCOL.md section 6. Agents are told apart by `parent_tool_use_id`:
None is the lead; otherwise the id of the lead's Agent tool call that started the subagent.

    python metrics.py stream.jsonl [--quirks '{"port": ["Address already in use"]}']
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

LEAD = "lead"
# Claude Code's own permission-denial texts (2.1.353). The pre-K amendment (PROTOCOL.md
# section 11, fix 3) removed the generic "was blocked" and "permission denied by", which a
# KrewKal hook's block message could match and so hide a failure as a denial.
PERMISSION_MARKERS = (
    "requires approval",
    "Permission to use",
    "haven't granted it yet",
    "Permission prompts are not available",
)
# A KrewKal hook block, pause or refused rewrite (krewkal.connectors.shim.render): counted in
# its own row and also as a failing command (fix 3).
KREWKAL_MARKERS = ("krewkal", "KrewKal")
# KrewKal's MCP tools: `mcp__krewkal__*` from an MCP entry, `mcp__plugin_krewkal_krewkal__*`
# from the Claude Code plugin that `krewkal connect claude` installs on main (PROTOCOL.md 11.9).
KK_TOOL_PREFIXES = ("mcp__krewkal__", "mcp__plugin_krewkal_krewkal__")


def kk_tool(name: object) -> str | None:
    """The KrewKal tool's short name (post, inbox, keep, recall, run_status), or None."""
    for p in KK_TOOL_PREFIXES:
        if str(name).startswith(p):
            return str(name)[len(p) :]
    return None


QUIRK_FLAGS = {
    "port": "--port",
    "tz": "--tz",
    "workers": "--workers",
    "fixtures": "--fixtures",
    "golden_dir": "--golden-dir",
}
# A `tools/check.py` call failed when its own output says so, whatever the exit code: a check
# piped to `tail` exits 0 (fix 2).
CHECK_CMD = "tools/check.py"
CHECK_RUN_RE = re.compile(r"\bpython3?(\.\d+)?\s+(\S*/)?tools/check\.py\b")
# The check's own verdict line, a pytest summary, or pytest failure detail (a check piped to
# `head` loses the summary but keeps the failure detail).
CHECK_FAILED_RE = re.compile(
    r"^check [\w.-]+: FAILED|^=+ .*\b\d+ (failed|errors?)\b|^\d+ (failed|errors?)\b"
    r"|short test summary info|^(FAILED|ERROR) tests/|^_{3,} .+ _{3,}$|^E {3}",
    re.M,
)


def _toks(u: dict[str, Any]) -> int:
    return int(
        u.get("input_tokens", 0)
        + u.get("cache_read_input_tokens", 0)
        + u.get("cache_creation_input_tokens", 0)
        + u.get("output_tokens", 0)
    )


def _ctx(u: dict[str, Any]) -> int:
    return int(
        u.get("input_tokens", 0)
        + u.get("cache_read_input_tokens", 0)
        + u.get("cache_creation_input_tokens", 0)
    )


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            _text(c.get("text", c.get("content", ""))) if isinstance(c, dict) else str(c)
            for c in content
        )
    return str(content or "")


def _norm_cmd(cmd: str) -> str:
    return re.sub(r"\s+", " ", cmd.strip())


def parse(
    path: Path, quirks: dict[str, list[str]] | None = None, ws: str | None = None
) -> dict[str, Any]:
    quirks = quirks or {}
    msgs: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    tools: dict[str, dict[str, Any]] = {}
    tool_order: list[str] = []
    result: dict[str, Any] = {}
    results: list[dict[str, Any]] = []
    init: dict[str, Any] = {}
    spawns: dict[str, dict[str, Any]] = {}
    hook_context_chars = 0
    hook_chars_by_agent: dict[str, int] = defaultdict(int)
    hook_rewrites = 0
    denials: dict[str, dict[str, Any]] = {}
    rate_limit_retries = 0
    quota_day_errors = 0
    for line in path.read_text(errors="replace").splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        t = m.get("type")
        agent = m.get("parent_tool_use_id") or LEAD
        if t == "system" and m.get("subtype") == "init":
            init = m
        elif t == "system" and "hook" in str(m.get("subtype", "")):
            n = len(json.dumps(m.get("output", m)))
            hook_context_chars += n
            hook_chars_by_agent[agent] += n
            if "updatedInput" in json.dumps(m):
                hook_rewrites += 1
        elif t == "system" and m.get("subtype") == "permission_denied":
            denials[str(m.get("tool_use_id"))] = m
        elif t == "system" and m.get("subtype") == "api_retry":
            if m.get("error_status") == 429:
                rate_limit_retries += 1
        elif t == "assistant":
            msg = m.get("message", {})
            mid = msg.get("id") or f"anon{len(order)}"
            u = msg.get("usage", {}) or {}
            if mid not in msgs:
                msgs[mid] = {"agent": agent, "usage": dict(u)}
                order.append(mid)
            else:  # streamed in parts: keep the largest value seen per field
                old = msgs[mid]["usage"]
                for k, v in u.items():
                    if isinstance(v, int) and v > int(old.get(k, 0) or 0):
                        old[k] = v
            for c in msg.get("content", []):
                if c.get("type") == "tool_use" and c.get("id") not in tools:
                    tools[c["id"]] = {
                        "agent": agent,
                        "name": c.get("name"),
                        "input": c.get("input", {}),
                        "error": None,
                        "out": "",
                    }
                    tool_order.append(c["id"])
                    if c.get("name") in ("Agent", "Task"):
                        spawns[c["id"]] = {
                            "description": c.get("input", {}).get("description"),
                            "prompt_chars": len(c.get("input", {}).get("prompt", "")),
                        }
        elif t == "user":
            content = m.get("message", {}).get("content", [])
            if not isinstance(content, list):
                continue
            meta = {
                x.get("id"): x for x in (m.get("tool_result_meta") or []) if isinstance(x, dict)
            }
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    tid = c.get("tool_use_id")
                    if tid in tools:
                        tools[tid]["error"] = bool(c.get("is_error"))
                        tools[tid]["out"] = _text(c.get("content"))[:20000]
                        mt = meta.get(tid, {})
                        tools[tid]["denied"] = mt.get("non_execution_kind") == "user-rejected"
                    if tid in spawns and isinstance(m.get("tool_use_result"), dict):
                        r = m["tool_use_result"]
                        spawns[tid].update(
                            {
                                "status": r.get("status"),
                                "duration_ms": r.get("totalDurationMs"),
                                "tool_uses": r.get("totalToolUseCount"),
                            }
                        )
        elif t == "result":
            # With background subagents one session emits a result per lead turn segment.
            # Cost and modelUsage are cumulative (the last one holds the total); duration_ms
            # and num_turns are per segment.
            result = m
            results.append(m)
        if "Too many tokens per day" in line:
            quota_day_errors += 1

    # per agent
    agents: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "tokens": 0,
            "output_tokens": 0,
            "api_calls": 0,
            "ctx_start": None,
            "tool_calls": 0,
        }
    )
    for mid in order:
        a = agents[msgs[mid]["agent"]]
        u = msgs[mid]["usage"]
        a["tokens"] += _toks(u)
        a["output_tokens"] += int(u.get("output_tokens", 0))
        a["api_calls"] += 1
        if a["ctx_start"] is None:
            a["ctx_start"] = _ctx(u)
    for tid in tool_order:
        agents[tools[tid]["agent"]]["tool_calls"] += 1
    subs = [k for k in agents if k != LEAD]

    # files read by more than one agent, and re-reads overall
    readers: dict[str, set[str]] = defaultdict(set)
    reads: dict[str, int] = defaultdict(int)
    for tid in tool_order:
        x = tools[tid]
        if x["name"] == "Read":
            p = str(x["input"].get("file_path", ""))
            if ws and p.startswith(ws):
                p = p[len(ws) :].lstrip("/")
            readers[p].add(x["agent"])
            reads[p] += 1
    multi_agent_files = sorted(p for p, s in readers.items() if len(s) > 1)

    # failing commands, quirk hits and repeats
    bash = [(t, tools[t]) for t in tool_order if tools[t]["name"] == "Bash"]

    def krewkal_block(tid: str, b: dict[str, Any]) -> bool:
        d = denials.get(tid)
        txt = json.dumps(d) if d else (b["out"] if b["error"] else "")
        hooky = bool(d and "hook" in str(d.get("decision_reason_type", "")).lower())
        return hooky or any(mk in txt for mk in KREWKAL_MARKERS)

    def cc_denied(tid: str, b: dict[str, Any]) -> bool:
        if krewkal_block(tid, b):
            return False
        return (
            tid in denials
            or bool(b.get("denied"))
            or (b["error"] and any(mk in b["out"] for mk in PERMISSION_MARKERS))
        )

    def check_failed(b: dict[str, Any]) -> bool:
        return bool(CHECK_RUN_RE.search(str(b["input"].get("command", "")))) and bool(
            CHECK_FAILED_RE.search(b["out"])
        )

    kk_blocked = [b for tid, b in bash if krewkal_block(tid, b)]
    denied = [b for tid, b in bash if cc_denied(tid, b)]
    failing = [
        b
        for tid, b in bash
        if not cc_denied(tid, b) and (b["error"] or check_failed(b) or krewkal_block(tid, b))
    ]
    masked = [b for tid, b in bash if not b["error"] and check_failed(b)]
    quirk_hits: dict[str, list[str]] = {q: [] for q in quirks}
    for b in failing:
        cmd = str(b["input"].get("command", ""))
        blocked_check = bool(CHECK_RUN_RE.search(cmd)) and any(b is x for x in kk_blocked)
        for q, sigs in quirks.items():
            # A KrewKal block of a check command that lacks the quirk's flag counts as a failure
            # on that quirk: the block text carries no quirk signature (fix 3).
            flag = QUIRK_FLAGS.get(q)
            if any(s in b["out"] for s in sigs) or (blocked_check and flag and flag not in cmd):
                quirk_hits[q].append(b["agent"])
    seen_cmd: dict[str, int] = defaultdict(int)
    repeated_fail_cmds = 0
    for b in failing:
        k = _norm_cmd(str(b["input"].get("command", "")))
        seen_cmd[k] += 1
        if seen_cmd[k] > 1:
            repeated_fail_cmds += 1

    mu = result.get("modelUsage", {}) or {}
    agg = {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}
    for u in mu.values():
        agg["input"] += u.get("inputTokens", 0)
        agg["output"] += u.get("outputTokens", 0)
        agg["cache_read"] += u.get("cacheReadInputTokens", 0)
        agg["cache_creation"] += u.get("cacheCreationInputTokens", 0)
    # Conservative estimate for runs stopped before Claude Code's final cost line: per-call usage
    # at Sonnet 4.6 list price, times 1.5 (streamed output counts are partial; on the baseline
    # the unscaled figure was 0.68 to 0.80 of the reported cost).
    est = 0.0
    for mid in order:
        u = msgs[mid]["usage"]
        est += (
            3.0 * u.get("input_tokens", 0)
            + 0.30 * u.get("cache_read_input_tokens", 0)
            + 3.75 * u.get("cache_creation_input_tokens", 0)
            + 15.0 * u.get("output_tokens", 0)
        ) / 1e6
    sub_ctx = [agents[s]["ctx_start"] for s in subs if agents[s]["ctx_start"] is not None]
    names = [tools[t]["name"] for t in tool_order]
    kk_tool_chars: dict[str, int] = defaultdict(int)
    for tid in tool_order:
        if kk_tool(tools[tid]["name"]):
            kk_tool_chars[tools[tid]["agent"]] += len(tools[tid]["out"])
    # cross-agent repeats: per quirk, agents other than the first (in stream order) that failed
    cross = {q: max(0, len(dict.fromkeys(v)) - 1) for q, v in quirk_hits.items()}
    return {
        "subtype": result.get("subtype"),
        "is_error": any(bool(r.get("is_error")) for r in results),
        "terminal_reason": result.get("terminal_reason"),
        "cost_usd": result.get("total_cost_usd"),
        "cost_usd_estimate": round(1.5 * est, 4),
        "num_turns": sum(int(r.get("num_turns") or 0) for r in results),
        "duration_ms": sum(int(r.get("duration_ms") or 0) for r in results),
        "result_segments": len(results),
        "tokens": agg,
        "tokens_total": sum(agg.values()),
        "model_usage": {
            k: {
                kk: v.get(kk)
                for kk in (
                    "inputTokens",
                    "outputTokens",
                    "cacheReadInputTokens",
                    "cacheCreationInputTokens",
                    "costUSD",
                )
            }
            for k, v in mu.items()
        },
        "model": init.get("model"),
        "claude_code_version": init.get("claude_code_version"),
        "subagents": len(subs),
        "subagent_stats": result.get("subagent_stats"),
        "agents": {k: dict(v) for k, v in agents.items()},
        "spawns": spawns,
        "lead_ctx_start": agents[LEAD]["ctx_start"] if LEAD in agents else None,
        "subagent_ctx_start_mean": (sum(sub_ctx) / len(sub_ctx)) if sub_ctx else None,
        "subagent_ctx_start_max": max(sub_ctx) if sub_ctx else None,
        "subagent_tokens_mean": (sum(agents[s]["tokens"] for s in subs) / len(subs))
        if subs
        else None,
        "lead_tokens": agents[LEAD]["tokens"] if LEAD in agents else 0,
        "tool_calls": len(tool_order),
        "tool_counts": {n: names.count(n) for n in sorted({str(n) for n in names})},
        "files_read_by_multiple_agents": len(multi_agent_files),
        "multi_agent_files": multi_agent_files[:50],
        "redundant_reads": sum(n - 1 for n in reads.values() if n > 1),
        "bash_calls": len(bash),
        "failing_commands": len(failing),
        "permission_denials": len(denied),
        "repeated_failing_commands": repeated_fail_cmds,
        "quirk_hits": {q: len(v) for q, v in quirk_hits.items()},
        "quirk_agents": {q: len(set(v)) for q, v in quirk_hits.items()},
        "quirk_repeat_hits": sum(max(0, len(v) - 1) for v in quirk_hits.values()),
        "quirk_hits_total": sum(len(v) for v in quirk_hits.values()),
        "quirk_cross_agent": cross,
        "quirk_cross_agent_repeats": sum(cross.values()),
        "check_fail_masked_exit0": len(masked),
        "krewkal_blocked": len(kk_blocked),
        "krewkal_rewritten": hook_rewrites,
        "board_calls": sum(1 for n in names if kk_tool(n)),
        "board_posts": sum(1 for n in names if kk_tool(n) == "post"),
        "board_inbox_reads": sum(1 for n in names if kk_tool(n) == "inbox"),
        "kk_keeps": sum(1 for n in names if kk_tool(n) == "keep"),
        "kk_recalls": sum(1 for n in names if kk_tool(n) == "recall"),
        "kk_tools_available": sorted(str(x) for x in init.get("tools", []) if kk_tool(x)),
        "hook_context_chars": hook_context_chars,
        "hook_context_chars_by_agent": dict(hook_chars_by_agent),
        "krewkal_tool_output_chars_by_agent": dict(kk_tool_chars),
        "krewkal_delivered_chars_per_agent": (
            (hook_context_chars + sum(kk_tool_chars.values())) / max(1, len(agents))
        ),
        "rate_limit_retries": rate_limit_retries,
        "quota_day_errors": quota_day_errors,
        "metrics_version": 2,
        "final_text": str(result.get("result") or "")[:1500],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("stream")
    ap.add_argument("--quirks", default="{}")
    a = ap.parse_args()
    print(json.dumps(parse(Path(a.stream), json.loads(a.quirks)), indent=1))


if __name__ == "__main__":
    main()
