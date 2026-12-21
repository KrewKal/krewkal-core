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
PERMISSION_MARKERS = (
    "requires approval",
    "Permission to use",
    "was blocked",
    "permission denied by",
    "haven't granted it yet",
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
            hook_context_chars += len(json.dumps(m.get("output", m)))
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
    bash = [tools[t] for t in tool_order if tools[t]["name"] == "Bash"]
    failing = [
        b
        for b in bash
        if b["error"]
        and not b.get("denied")
        and not any(mk in b["out"] for mk in PERMISSION_MARKERS)
    ]
    denied = [
        b
        for b in bash
        if b.get("denied") or (b["error"] and any(mk in b["out"] for mk in PERMISSION_MARKERS))
    ]
    quirk_hits: dict[str, list[str]] = {q: [] for q in quirks}
    for b in failing:
        for q, sigs in quirks.items():
            if any(s in b["out"] for s in sigs):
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
    sub_ctx = [agents[s]["ctx_start"] for s in subs if agents[s]["ctx_start"] is not None]
    names = [tools[t]["name"] for t in tool_order]
    return {
        "subtype": result.get("subtype"),
        "is_error": any(bool(r.get("is_error")) for r in results),
        "terminal_reason": result.get("terminal_reason"),
        "cost_usd": result.get("total_cost_usd"),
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
        "board_calls": sum(1 for n in names if str(n).startswith("mcp__krewkal__")),
        "hook_context_chars": hook_context_chars,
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
