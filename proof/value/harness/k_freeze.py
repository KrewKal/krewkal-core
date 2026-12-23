"""Freeze what arm K injects, before the first counted K run (pre-K amendment, fix 6).

    uv run python proof/value/harness/k_freeze.py [--smoke-raw results/k-smoke/raw]

Writes results/k/freeze/: the KrewKal commit (kk-commit.txt, from the build in $KKVB_ROOT), the
MCP server's initialize instructions and tools/list descriptions, every hook output recorded in
the smoke runs' transcripts (--include-hook-events), and a grep of the KrewKal source at that
commit for benchmark-specific strings, which must come back empty. Exits 1 if it does not.
No KrewKal change is allowed between this freeze and the last K run; a change means a new
freeze and a fresh set of K runs.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import grade as G  # noqa: E402, N812
import k_arm  # noqa: E402

ROOT = Path(os.environ.get("KKVB_ROOT", "/private/tmp/kkvb"))
NEEDLES = ["harbor", "check.py", "--port", "--tz", "--workers", "--fixtures", "--golden-dir"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke-raw", default=str(G.VALUE / "results" / "k-smoke" / "raw"))
    ap.add_argument("--label", default="k", help="results/<label>/freeze (k, or k2 per 11.10)")
    a = ap.parse_args()
    out = G.VALUE / "results" / a.label / "freeze"
    out.mkdir(parents=True, exist_ok=True)
    commit = (ROOT / "kk-commit.txt").read_text().strip()
    (out / "kk-commit.txt").write_text(commit + "\n")
    needles = NEEDLES + [les["id"] for les in G.load_lessons()]
    src = ROOT / "kk-src"
    hits: list[str] = []
    for n in needles:
        r = subprocess.run(
            ["grep", "-rnF", "--", n, str(src / "src")],  # noqa: S603, S607
            capture_output=True,
            text=True,
            check=False,
        )
        hits += [f"{n}: {ln}" for ln in r.stdout.splitlines()]
    (out / "source-grep.txt").write_text(
        f"KrewKal {commit}: grep for {len(needles)} benchmark strings "
        f"(task flags, 'harbor', 'check.py', every lesson id)\n"
        + ("\n".join(hits) or "(empty)")
        + "\n"
    )
    # 11.9: K homes are seeded per run (no template home any more). The MCP server's
    # instructions and tool list do not depend on the home's contents; a fresh private home
    # with no daemon is enough for initialize and tools/list.
    tmpl = ROOT / "k-freeze" / "home"
    (tmpl / ".krewkal").mkdir(mode=0o700, parents=True, exist_ok=True)
    seed_ws = ROOT / "k-freeze"
    kk = str(ROOT / "kk-venv" / "bin" / "krewkal")
    # What `krewkal connect claude` installed in the smoke runs: the Claude Code plugin (hooks,
    # MCP entry, skill). Saved with the temp paths as written.
    plugin_out = out / "plugin"
    for prep in sorted(Path(a.smoke_raw).glob("*/k-prep.json")):
        src_dir = Path(json.loads(prep.read_text())["plugin_dir"])
        dst = plugin_out / prep.parent.name
        for rel in (
            ".mcp.json",
            "hooks/hooks.json",
            ".claude-plugin/plugin.json",
            "skills/krewkal/SKILL.md",
        ):
            if (src_dir / rel).exists():
                (dst / rel).parent.mkdir(parents=True, exist_ok=True)
                (dst / rel).write_bytes((src_dir / rel).read_bytes())
        (dst / "k-prep.json").write_bytes(prep.read_bytes())
    init = subprocess.run(  # initialize + tools/list in one session
        [kk, "mcp", "--tool", "claude_code"],
        cwd=seed_ws,
        env=k_arm._env(tmpl),
        input="".join(
            json.dumps(m) + "\n"
            for m in (
                {
                    "jsonrpc": "2.0",
                    "id": 0,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "kkvb-freeze", "version": "1"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
        ),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    (out / "mcp-initialize-and-tools.jsonl").write_text(init.stdout)
    hooks = []
    for stream in sorted(Path(a.smoke_raw).glob("*/stream.jsonl")):
        for ln in stream.read_text(errors="replace").splitlines():
            if '"hook' in ln and '"type":"system"' in ln.replace(" ", ""):
                hooks.append(ln)
    (out / "hook-outputs.jsonl").write_text("\n".join(hooks) + ("\n" if hooks else ""))
    print(f"freeze at {commit}: {len(hits)} source hits, {len(hooks)} hook events -> {out}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
