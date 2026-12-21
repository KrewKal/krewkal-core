"""Replay the shell commands of one recorded Claude Code run, agent by agent, for a terminal clip.

    python replay_transcript.py <stream.jsonl> --title "..." --quirks '{"port": ["..."]}'

Reads a real stream-json transcript from the value benchmark (proof/value) and prints, in the
order they happened, every Bash command each agent ran and the first line that explains its
result. Nothing is invented: commands and output lines are copied from the transcript; only
the timing is compressed (a fixed pause per event). Agent names are assigned in order of first
appearance (lead, subagent 1, 2, 3).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

C = {
    "dim": "\033[2;37m",
    "red": "\033[1;31m",
    "grn": "\033[1;32m",
    "yel": "\033[1;33m",
    "cyn": "\033[1;36m",
    "mag": "\033[1;35m",
    "blu": "\033[1;34m",
    "off": "\033[0m",
}
AGENT_COLOURS = ["blu", "cyn", "mag", "yel"]


def say(text: str, pause: float) -> None:
    print(text, flush=True)
    time.sleep(pause)


def explain(out: str, ok: bool) -> str:
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if ok:
        for ln in reversed(lines):
            if re.search(r"\d+ passed|check \w+: ok", ln):
                return ln[:96]
        return "ok"
    for pat in (
        r"^E\s+(\w+Error.*)",
        r"^(\w+Error: .*)",
        r"(Address already in use)",
        r"^(FAILED .*)",
        r"(\d+ (?:passed|failed).*)",
        r"^(check \w+: \w+)",
    ):
        for ln in lines:
            m = re.search(pat, ln)
            if m:
                return m.group(1)[:96]
    return (lines[-1] if lines else ("ok" if ok else "error"))[:96]


def main() -> int:  # noqa: PLR0912
    ap = argparse.ArgumentParser()
    ap.add_argument("stream", type=Path)
    ap.add_argument("--title", required=True)
    ap.add_argument("--quirks", default="{}")
    ap.add_argument("--pause", type=float, default=0.9)
    ap.add_argument(
        "--footer",
        default="No shared memory in this run. An agent learns a quirk "
        "from its own failure or from what the lead passes on.",
    )
    a = ap.parse_args()
    quirks: dict[str, list[str]] = json.loads(a.quirks)
    calls: dict[str, tuple[str, str]] = {}
    names: dict[str, str] = {}
    events: list[tuple[str, str, bool, str]] = []
    for line in a.stream.read_text().splitlines():
        m = json.loads(line)
        agent = m.get("parent_tool_use_id") or "lead"
        if m.get("type") == "assistant":
            for c in m["message"].get("content", []):
                if c.get("type") == "tool_use" and c.get("name") == "Bash":
                    calls[c["id"]] = (agent, str(c["input"].get("command", "")))
        elif m.get("type") == "user" and isinstance(m["message"].get("content"), list):
            for c in m["message"]["content"]:
                if isinstance(c, dict) and c.get("tool_use_id") in calls:
                    ag, cmd = calls.pop(c["tool_use_id"])
                    out = c.get("content")
                    out = out if isinstance(out, str) else json.dumps(out)
                    events.append((ag, cmd, not c.get("is_error"), out))
    for ag, _c, _o, _x in events:
        if ag not in names:
            subs = sum(1 for n in names.values() if n != "lead")
            names[ag] = "lead" if ag == "lead" else f"subagent {subs + 1}"
    say(f"{C['dim']}# {a.title}{C['off']}", 2.5)
    say(
        f"{C['dim']}# Every shell command the agents ran, in order, copied from the run's "
        f"transcript. Time compressed.{C['off']}",
        2.5,
    )
    hits: dict[str, set[str]] = {q: set() for q in quirks}
    nhits: dict[str, int] = dict.fromkeys(quirks, 0)
    for ag, cmd, ok, out in events:
        if any(k in out for k in ("requires approval", "require approval", "Permission to use")):
            continue
        who = names[ag]
        col = AGENT_COLOURS[list(names.values()).index(who) % len(AGENT_COLOURS)]
        short = re.sub(r"(?:/private)?/tmp/kkvb/ws/[^/]+/harbor/", "", cmd.replace(" 2>&1", ""))
        short = re.sub(r"\s+", " ", short)[:88]
        print(f"{C[col]}[{who}]{C['off']} $ {short}", flush=True)
        time.sleep(0.35)
        tag = ""
        if not ok:
            for q, sigs in quirks.items():
                if any(s in out for s in sigs):
                    hits[q].add(who)
                    nhits[q] += 1
                    tag = f"  {C['yel']}<- {q} quirk, hit {nhits[q]}{C['off']}"
        mark = f"{C['grn']}ok{C['off']}" if ok else f"{C['red']}FAILED{C['off']}"
        detail = explain(out, ok)
        say(f"    {mark}" + ("" if detail == "ok" else f"  {detail}") + tag, a.pause)
    say("", 0.5)
    for q in quirks:
        say(
            f"{C['yel']}{q} quirk:{C['off']} {nhits[q]} failed commands, by "
            f"{len(hits[q])} agent(s): {', '.join(sorted(hits[q])) or 'none'}",
            1.5,
        )
    say(f"{C['dim']}# {a.footer}{C['off']}", 4.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
