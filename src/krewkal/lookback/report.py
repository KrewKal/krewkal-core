"""The ``krewkal.lookback/1`` document and its terminal and Markdown forms (lookback.md).

Numbers first, then at most a few redacted examples per finding, each with one line on
what KrewKal would do about it. Secrets were replaced by ``[redacted:<type>]`` before
anything reached this module; output text was never kept.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

from krewkal.lookback.analyze import (
    KIND_LABELS,
    KINDS,
    REREAD_WOULD,
    Lookback,
    _home_rel,
    failure_would,
)
from krewkal.lookback.sources import ScanStats
from krewkal.recorder.ids import format_ts
from krewkal.roi.prices import format_usd

SCHEMA = "krewkal.lookback/1"
MAX_ROWS = 10
LOCAL_NOTE = (
    "Read-only and local: nothing was sent off this machine, nothing was recorded, and "
    "no setting was changed."
)
COST_BASIS = "estimate at Claude API list prices for the turns that issued the repeats; not a bill"
DEMO_LABEL = "DEMO DATA"
DEMO_NOTE = (
    "DEMO DATA: sample transcripts bundled with KrewKal, not your agents. Run "
    "'krewkal lookback' without --demo to read your own."
)
#: Kinds that no shipped rule covers, as named in "what to try next".
UNCOVERED = {
    "push_main": "pushes to main",
    "env_read": ".env reads",
    "infra_apply": "cluster changes",
}
_RULE_ID = re.compile(r"\bby ((?:builtin\.|no-|push-)[\w.-]+)")


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {many or word + 's'}"


def build_doc(  # noqa: PLR0913 - keyword-only inputs of one report
    lb: Lookback,
    stats: ScanStats,
    *,
    since: datetime,
    until: datetime,
    days: int,
    sources: list[str],
    demo: bool = False,
) -> dict[str, Any]:
    """The JSON document. ``demo``: the bundled sample transcripts, labelled as such."""
    risky = []
    for key, label in KINDS:
        kind = lb.kinds[key]
        if not kind.count:
            continue
        risky.append(
            {
                "kind": key,
                "label": label,
                "count": kind.count,
                "unattended": kind.unattended,
                "sessions": len(kind.sessions),
                "detail": dict(kind.detail.most_common(8)),
                "examples": list(kind.examples),
                "krewkal_would": kind.would.most_common(1)[0][0],
            }
        )
    repeats = lb.repeated_failures()
    failures = [
        {
            "command": f.signature,
            "error": f.error,
            "tool": f.tool,
            "project": _home_rel(f.workspace, lb.user_home),
            "hits": f.count,
            "agents": len(f.contexts),
            "sessions": len(f.sessions),
            "repeat_tokens": f.repeat_tokens,
            "repeat_cost_usd_micros": f.repeat_cost_micros,
            "repeats_unpriced": f.unpriced,
            "krewkal_would": failure_would(f),
        }
        for f in repeats[:MAX_ROWS]
    ]
    rereads = lb.shared_rereads()
    reread_rows = [
        {
            "path": _home_rel(r.path, lb.user_home),
            "agents": len(r.agents),
            "reads": r.reads,
            "extra_tokens_est": r.extra_chars // 4,
            "extra_cost_usd_micros": r.extra_cost_micros,
            "krewkal_would": REREAD_WOULD,
        }
        for r in rereads[:MAX_ROWS]
    ]
    secrets = lb.kinds["secret_in_command"].count + lb.kinds["secret_in_output"].count
    totals = {
        # Distinct calls: a call that shows several kinds is listed under each kind and
        # counted once here. Network calls are listed, never counted (lookback.md 3).
        "risky_calls": lb.risky_calls,
        "risky_unattended": lb.risky_unattended,
        "repeated_failures": len(repeats),
        "repeat_hits": sum(f.count - 1 for f in repeats),
        "repeat_cost_usd_micros": sum(f.repeat_cost_micros for f in repeats),
        "repeat_tokens": sum(f.repeat_tokens for f in repeats),
        "files_reread": len(rereads),
        "extra_reads": sum(r.reads - 1 for r in rereads),
        "reread_tokens_est": sum(r.extra_chars // 4 for r in rereads),
        "reread_cost_usd_micros": sum(r.extra_cost_micros for r in rereads),
        "secrets_found": sum(lb.secret_types.values()),
        "calls_with_secrets": secrets,
        "secret_types": dict(lb.secret_types.most_common()),
    }
    return {
        "schema": SCHEMA,
        "generated_at": format_ts(until),
        "window": {
            "days": days,
            "since": format_ts(since),
            "until": format_ts(until),
            "project": _home_rel(lb.project, lb.user_home) if lb.project else None,
        },
        "demo": demo,
        "local_only": True,
        "note": f"{DEMO_NOTE} {LOCAL_NOTE}" if demo else LOCAL_NOTE,
        "scanned": {
            "sources": sources,
            "files": stats.files,
            "files_skipped": stats.files_skipped,
            "sessions": len(stats.sessions),
            "subagents": len(stats.subagents),
            "tool_calls": lb.calls_in_project,
            "tool_calls_read": lb.calls,
            "projects": len(lb.projects),
            "ran_unattended": lb.ran_unattended,
            "refused": lb.refused,
            "failed": lb.failed,
            "by_source": dict(sorted(stats.sources.items())),
            "est_cost_usd_micros": lb.cost_micros,
            "unpriced_models": dict(lb.unpriced_models.most_common()),
            "first_call": format_ts(lb.first_ts) if lb.first_ts else None,
            "last_call": format_ts(lb.last_ts) if lb.last_ts else None,
        },
        "totals": totals,
        "risky": risky,
        "repeated_failures": failures,
        "rereads": reread_rows,
        "cost_basis": COST_BASIS,
        "next": next_steps(risky, demo=demo),
    }


def next_steps(risky: list[dict[str, Any]], *, demo: bool = False) -> list[str]:
    """What to try next, naming the shipped rules that match what was found."""
    lines = []
    if demo:
        lines.append("krewkal lookback        the same report on your own agents' transcripts")
    lines.append("krewkal init            connect your agent tools and apply a policy")
    rules = sorted(
        {
            m.group(1)
            for item in risky
            if "hardened policy" in str(item["krewkal_would"])
            for m in _RULE_ID.finditer(str(item["krewkal_would"]))
        }
    )
    if rules:
        lines.append(f"krewkal init --hardened  a policy with {', '.join(rules)}")
    else:
        lines.append(
            "krewkal init --hardened  start from the policy these calls were checked against"
        )
    uncovered = [UNCOVERED[str(i["kind"])] for i in risky if str(i["kind"]) in UNCOVERED]
    if uncovered:
        lines.append(f"no shipped rule for {', '.join(uncovered)}: lookback.md section 5 has some")
    lines.append("krewkal run start       give the agents one board, lessons and a flight recorder")
    return lines


def headline(doc: dict[str, Any]) -> list[str]:
    """Plain sentences: what the person did not know, biggest first."""
    t = doc["totals"]
    s = doc["scanned"]
    who = "The sample agents" if doc.get("demo") else "Your agents"
    lines = [
        f"{who} made {_plural(s['tool_calls'], 'tool call')} in "
        f"{_plural(s['sessions'], 'session')} ({_plural(s['subagents'], 'subagent')}) "
        f"over the last {_plural(doc['window']['days'], 'day')}; "
        f"{s['ran_unattended']:,} ran with no person asked."
    ]
    if t["risky_calls"]:
        lines.append(
            f"{_plural(t['risky_calls'], 'risky call')} ran"
            + (f", {t['risky_unattended']:,} of them unattended" if t["risky_unattended"] else "")
            + "."
        )
    if t["repeated_failures"]:
        lines.append(
            f"{_plural(t['repeated_failures'], 'failure')} hit again by another agent or "
            f"session: {_plural(t['repeat_hits'], 'repeat')}, "
            f"{t['repeat_tokens']:,} tokens and est. "
            f"{format_usd(t['repeat_cost_usd_micros'])} on the turns that repeated them"
            + (" (some models unpriced)" if doc["scanned"]["unpriced_models"] else "")
            + "."
        )
    if t["files_reread"]:
        lines.append(
            f"{_plural(t['files_reread'], 'file')} read by several agents of one session: "
            f"{_plural(t['extra_reads'], 'extra read')}, about "
            f"{t['reread_tokens_est']:,} tokens read again."
        )
    if t["secrets_found"]:
        lines.append(
            f"{_plural(t['secrets_found'], 'secret')} in commands or output "
            f"({_plural(t['calls_with_secrets'], 'call')}); values redacted, never shown."
        )
    if len(lines) == 1:
        lines.append("Nothing risky, repeated or re-read in this window.")
    return lines


def render_text(doc: dict[str, Any]) -> str:
    """Terminal output. ASCII only."""
    w = doc["window"]
    s = doc["scanned"]
    where = f" in {w['project']}" if w["project"] else ""
    read_from = ", ".join(s["by_source"]) or "none found"
    demo = bool(doc.get("demo"))
    t = _titler(demo, " [", "]")
    title = (
        f"KrewKal lookback, {DEMO_LABEL}: sample transcripts, not your agents"
        if demo
        else f"KrewKal lookback: the last {_plural(w['days'], 'day')} of your agents{where}"
    )
    out = [title, f"  {DEMO_NOTE}"] if demo else [title]
    out += [
        f"  {LOCAL_NOTE}",
        f"  Read {_plural(s['files'], 'transcript')} ({read_from}), "
        f"{_plural(s['projects'], 'project')}.",
        "",
    ]
    if demo:
        out.append(t("WHAT WE FOUND"))
    out += [f"  * {line}" for line in headline(doc)]
    if doc["risky"]:
        out += ["", t("RISKY CALLS THAT RAN")]
        for item in doc["risky"]:
            unattended = f", {item['unattended']:,} unattended" if item["unattended"] else ""
            out.append(f"  {item['count']:>6,}  {item['label']}{unattended}")
            if item["detail"] and item["kind"] in (
                "secret_in_command",
                "secret_in_output",
                "other_rule",
                "egress",
            ):
                shown = ", ".join(f"{k}: {v}" for k, v in list(item["detail"].items())[:4])
                out.append(f"          by type: {shown}")
            for example in item["examples"][:2]:
                out.append(f"          e.g. {example}")
            out.append(f"          KrewKal: {item['krewkal_would']}")
    if doc["repeated_failures"]:
        out += ["", t("THE SAME FAILURE, HIT AGAIN BY ANOTHER AGENT OR SESSION")]
        for row in doc["repeated_failures"]:
            cost = format_usd(row["repeat_cost_usd_micros"])
            if row["repeats_unpriced"]:
                cost += " + unpriced"
            out.append(
                f"  {row['hits']:>4}x  {row['command']}"
                f"  ({row['agents']} agents, {row['sessions']} sessions, "
                f"{row['repeat_tokens']:,} tokens, est. {cost} on repeats)"
            )
            if row["error"]:
                out.append(f"          error: {row['error']}")
            out.append(f"          KrewKal: {row['krewkal_would']}")
    if doc["rereads"]:
        out += ["", t("FILES RE-READ BY SEVERAL AGENTS OF ONE SESSION")]
        for row in doc["rereads"]:
            out.append(
                f"  {row['reads']:>4}x  {row['path']}  ({row['agents']} agents, "
                f"~{row['extra_tokens_est']:,} tokens read again)"
            )
        out.append(f"          KrewKal: {REREAD_WOULD}")
    unpriced = doc["scanned"]["unpriced_models"]
    out += [
        "",
        f"Costs are an {doc['cost_basis']}."
        + (
            f" No list price yet for {', '.join(sorted(unpriced))}: tokens counted, cost not."
            if unpriced
            else ""
        ),
        "Risky calls were checked against the hardened policy and your own .krewkal/policy.yml "
        "where there is one.",
        "",
        t("Next:"),
    ]
    out += [f"  {line}" for line in doc["next"]]
    return "\n".join(out)


def _titler(demo: bool, before: str, after: str) -> Callable[[str], str]:
    """Section titles, each marked as demo data in demo mode."""

    def title(text: str) -> str:
        return f"{text}{before}{DEMO_LABEL}{after}" if demo else text

    return title


def render_md(doc: dict[str, Any]) -> str:
    """Markdown output, for a pull request or a team channel."""
    w = doc["window"]
    s = doc["scanned"]
    demo = bool(doc.get("demo"))
    t = _titler(demo, " (", ")")
    out = [
        f"# KrewKal lookback, {DEMO_LABEL}: sample transcripts"
        if demo
        else f"# KrewKal lookback: the last {_plural(w['days'], 'day')}",
        "",
    ]
    if demo:
        out += [f"**{DEMO_NOTE}**", ""]
    out += [
        f"_{LOCAL_NOTE}_",
        "",
        f"Read {_plural(s['files'], 'transcript')}, {_plural(s['sessions'], 'session')}, "
        f"{_plural(s['subagents'], 'subagent')}, {_plural(s['tool_calls'], 'tool call')} "
        f"from {w['since']} to {w['until']}.",
        "",
        t("## What we found"),
        "",
    ]
    out += [f"- {line}" for line in headline(doc)]
    if doc["risky"]:
        out += [
            "",
            t("## Risky calls that ran"),
            "",
            "| Kind | Calls | Unattended | What KrewKal would do |",
            "|---|---:|---:|---|",
        ]
        for item in doc["risky"]:
            out.append(
                f"| {item['label'].replace('|', chr(92) + '|')} | {item['count']:,} | "
                f"{item['unattended']:,} | "
                f"{item['krewkal_would']} |"
            )
    if doc["repeated_failures"]:
        out += [
            "",
            t("## The same failure, hit again"),
            "",
            "| Command | Hits | Agents | Sessions | Tokens on repeats | Est. cost of repeats "
            "| What KrewKal would do |",
            "|---|---:|---:|---:|---:|---:|---|",
        ]
        for row in doc["repeated_failures"]:
            command = row["command"].replace("|", "\\|")
            out.append(
                f"| `{command}` | {row['hits']} | {row['agents']} | {row['sessions']} | "
                f"{row['repeat_tokens']:,} | {format_usd(row['repeat_cost_usd_micros'])}"
                f"{' + unpriced' if row['repeats_unpriced'] else ''} | {row['krewkal_would']} |"
            )
    if doc["rereads"]:
        out += [
            "",
            t("## Files re-read by several agents"),
            "",
            "| File | Reads | Agents | Tokens read again (est.) |",
            "|---|---:|---:|---:|",
        ]
        for row in doc["rereads"]:
            out.append(
                f"| `{row['path']}` | {row['reads']} | {row['agents']} | "
                f"{row['extra_tokens_est']:,} |"
            )
        out += ["", f"KrewKal: {REREAD_WOULD}."]
    out += ["", f"Costs are an {doc['cost_basis']}.", ""]
    return "\n".join(out)


__all__ = ["KIND_LABELS", "SCHEMA", "build_doc", "headline", "render_md", "render_text"]
