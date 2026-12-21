"""Arm K: KrewKal 2.0 as `krewkal connect claude_code` sets it up (PROTOCOL.md section 3).

Status: written against the contracts in docs/contracts (cli.md, mcp-tools.md, task-file.md,
hook-events.md) before the board, the MCP server and `connect` were merged to main. It has
not run. `preflight()` refuses to start until every command it needs exists, and says which
are missing. Run it with proof/value/run_k.sh.

What it does:
1. Builds KrewKal from origin/main into $KKVB_ROOT/kk-venv (never from a developer checkout).
2. Seeds one template home: `krewkal init`, a seeding run in a copy of the repo, one `keep` per
   pool lesson through the MCP server, `krewkal approve` for each (presence in TEST MODE, no
   person present), then ends the seeding run. Lesson text is identical to arm C.
3. Per run: copies the template home, starts a run from a task file holding the ticket, runs
   `krewkal connect claude_code` into the temp HOME, and hands the resulting hooks and MCP
   entry to the runner unchanged. After the agent exits it saves `krewkal board --json` and
   ends the run.

Isolation: every HOME and KREWKAL_HOME is under $KKVB_ROOT. The real ~/.krewkal, ~/.claude*
and ~/.claude.json are never read or written.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

CORE_REPO = Path(os.environ.get("KKVB_CORE_REPO", str(Path(__file__).resolve().parents[3])))
NEEDED = {  # command -> what the K arm uses it for
    "init": "create the KrewKal home",
    "run": "start and end the benchmark run",
    "connect": "write the Claude Code hooks and MCP entry",
    "mcp": "seed lessons with keep",
    "approve": "promote the seeded lessons",
    "board": "save the board after each run",
}


class NotReady(RuntimeError):
    pass


def _kk(ctx: dict[str, Any]) -> str:
    return str(ctx["krewkal"])


def _env(home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "KREWKAL_HOME": str(home / ".krewkal"),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "KREWKAL_TEST_PRESENCE": "ok",
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
        "NO_COLOR": "1",
    }


def _sh(
    argv: list[str], home: Path, cwd: Path | None = None, inp: str | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    p = subprocess.run(
        argv,
        cwd=cwd,
        env=_env(home),
        input=inp,
        capture_output=True,  # noqa: S603
        text=True,
        timeout=120,
        check=False,
    )
    if check and p.returncode != 0:
        raise NotReady(f"{' '.join(argv[:4])} failed ({p.returncode}): {p.stderr[-800:]}")
    return p


def build(root: Path) -> Path:
    """Install origin/main into a fresh venv; returns the krewkal executable."""
    src = root / "kk-src"
    shutil.rmtree(src, ignore_errors=True)
    src.mkdir(parents=True)
    subprocess.run(["git", "-C", str(CORE_REPO), "fetch", "-q", "origin"], check=True)  # noqa: S603, S607
    arch = subprocess.run(
        ["git", "-C", str(CORE_REPO), "archive", "origin/main"],  # noqa: S603, S607
        check=True,
        capture_output=True,
    ).stdout
    subprocess.run(["tar", "-x", "-C", str(src)], input=arch, check=True)  # noqa: S603, S607
    venv = root / "kk-venv"
    shutil.rmtree(venv, ignore_errors=True)
    subprocess.run(["uv", "venv", "-q", "-p", "3.12", str(venv)], check=True)  # noqa: S603, S607
    subprocess.run(
        ["uv", "pip", "install", "-q", "-p", str(venv / "bin" / "python"), str(src)],  # noqa: S603, S607
        check=True,
    )
    commit = subprocess.run(
        ["git", "-C", str(CORE_REPO), "rev-parse", "origin/main"],  # noqa: S603, S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (root / "kk-commit.txt").write_text(commit + "\n")
    return venv / "bin" / "krewkal"


def preflight(kk: Path, home: Path) -> list[str]:
    home.mkdir(parents=True, exist_ok=True)
    top = _sh([str(kk), "--help"], home, check=False).stdout
    # subcommands are the indented first words under "positional arguments"
    sec = top.split("positional arguments:", 1)[-1].split("options:", 1)[0]
    cmds = set(re.findall(r"^    (\w[\w-]*)\s", sec, flags=re.M))
    missing = [f"`krewkal {c}` ({why})" for c, why in NEEDED.items() if c not in cmds]
    if "connect" in cmds:
        h = _sh([str(kk), "connect", "--help"], home, check=False).stdout
        if "claude_code" not in h and "claude-code" not in h:
            missing.append("`krewkal connect claude_code`")
    return missing


def task_file(task: dict[str, Any]) -> str:
    return (
        f'---\nkrewkal:\n  version: 1\n  channels: ["board"]\n  deadline: 1h\n---\n'
        f"# Task: {task['id']} {task['title']}\n\n## Description\n{task['summary']}\n\n"
        f"## Technical Requirements\n- Part 1: {task['part1']}\n- Part 2: {task['part2']}\n"
        f"- Part 3: {task['part3']}\n\n## Acceptance Criteria\n"
        f"- `python3 tools/check.py {task['module']}` passes.\n"
    )


def _mcp_call(
    kk: str, home: Path, cwd: Path, calls: list[tuple[str, dict[str, Any]]]
) -> list[dict[str, Any]]:
    """One stdio session with `krewkal mcp`: initialize, then each tools/call in order."""
    msgs = [
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "kkvb-seed", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]
    msgs += [
        {
            "jsonrpc": "2.0",
            "id": i + 1,
            "method": "tools/call",
            "params": {"name": n, "arguments": args},
        }
        for i, (n, args) in enumerate(calls)
    ]
    p = _sh(
        [kk, "mcp", "--tool", "claude_code"],
        home,
        cwd=cwd,
        inp="".join(json.dumps(m) + "\n" for m in msgs),
    )
    out = [json.loads(ln) for ln in p.stdout.splitlines() if ln.strip().startswith("{")]
    return [o for o in out if isinstance(o.get("id"), int) and o["id"] > 0]


def prepare_bench(root: Path, lessons: list[dict[str, str]]) -> dict[str, Any]:
    import grade as G  # noqa: N812

    kk = Path(os.environ["KKVB_KREWKAL"]) if os.environ.get("KKVB_KREWKAL") else build(root)
    tmpl = root / "k-template"
    shutil.rmtree(tmpl, ignore_errors=True)
    home = tmpl / "home"
    missing = preflight(kk, home)
    if missing:
        raise NotReady("KrewKal on origin/main lacks: " + "; ".join(missing))
    (home / ".krewkal").mkdir(parents=True, exist_ok=True)
    py = kk.parent / "python"
    subprocess.run(
        [
            str(py),
            "-I",
            "-c",
            "import sys; from pathlib import Path; "  # noqa: S603
            "from krewkal.core.presence.testmode import write_marker; "
            "write_marker(Path(sys.argv[1]), Path(sys.argv[2]))",
            str(home),
            str(home / ".krewkal"),
        ],
        check=True,
        env=_env(home),
    )
    seed_ws = G.make_workspace(tmpl / "seed", "A", [])
    _sh([str(kk), "init", "--no-service", "--insecure-file-keys", str(seed_ws)], home, cwd=seed_ws)
    tf = tmpl / "seed.code-task.md"
    tf.write_text(
        "# Task: seed team lessons\n\n## Description\nSeed the lesson pool.\n\n"
        "## Technical Requirements\n- none\n\n## Acceptance Criteria\n- none\n"
    )
    _sh([str(kk), "run", "start", str(tf)], home, cwd=seed_ws, inp="y\n")
    status = json.loads(_sh([str(kk), "run", "status", "--json"], home, cwd=seed_ws).stdout)
    task_id = status.get("task_id") or status.get("task", {}).get("task_id")
    calls = [
        (
            "keep",
            {
                "task_id": task_id,
                "title": les["id"],
                "sections": {"key_facts": [les["text"]]},
                "paths": [f"harbor/{les['module']}/**"],
            },
        )
        for les in lessons
    ]
    ids: list[str] = []
    for i in range(0, len(calls), 50):
        for r in _mcp_call(str(kk), home, seed_ws, calls[i : i + 50]):
            sc = r.get("result", {}).get("structuredContent", {})
            if not sc.get("lesson_id"):
                raise NotReady(f"keep failed: {json.dumps(r)[:400]}")
            ids.append(sc["lesson_id"])
    for lid in ids:
        _sh([str(kk), "approve", lid], home, cwd=seed_ws, inp="y\n")
    _sh([str(kk), "run", "end"], home, cwd=seed_ws)
    _stop_daemon(home)
    (tmpl / "seeded.json").write_text(json.dumps({"lessons": len(ids)}))
    return {"krewkal": str(kk), "template": str(home), "lessons_seeded": len(ids)}


def _stop_daemon(home: Path) -> None:
    pid = home / ".krewkal" / "run" / "krewkald.pid"
    if pid.exists():
        with contextlib.suppress(ValueError, ProcessLookupError):
            os.kill(int(pid.read_text().strip()), 15)


def prepare_run(
    ctx: dict[str, Any], home: Path, ws: Path, task: dict[str, Any], run_dir: Path
) -> dict[str, Any]:
    kk = _kk(ctx)
    shutil.rmtree(home, ignore_errors=True)
    shutil.copytree(ctx["template"], home, symlinks=True)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    tf = run_dir / f"{task['id']}.code-task.md"
    tf.write_text(task_file(task))
    _sh([kk, "init", "--no-service", "--insecure-file-keys", str(ws)], home, cwd=ws, check=False)
    _sh([kk, "run", "start", str(tf)], home, cwd=ws, inp="y\n")
    _sh([kk, "connect", "claude_code", "--scope", "user"], home, cwd=ws, inp="y\n")
    settings_p = home / ".claude" / "settings.json"
    settings = json.loads(settings_p.read_text()) if settings_p.exists() else {}
    mcp: dict[str, Any] = {"mcpServers": {}}
    for cand in (home / ".claude.json", home / ".claude" / ".claude.json"):
        if cand.exists():
            servers = json.loads(cand.read_text()).get("mcpServers", {})
            mcp["mcpServers"].update({k: v for k, v in servers.items() if "krewkal" in k})
    mcp["mcpServers"].update({k: v for k, v in settings.pop("mcpServers", {}).items()})
    if not mcp["mcpServers"] or not settings.get("hooks"):
        raise NotReady("connect wrote no MCP entry or no hooks into the temp home")
    names = list(mcp["mcpServers"])
    return {
        "settings": settings,
        "mcp": mcp,
        "env": {"KREWKAL_HOME": str(home / ".krewkal")},
        "allowed": [f"mcp__{n}" for n in names],
    }


def finish_run(ctx: dict[str, Any], home: Path, run_dir: Path, keep: Path) -> None:
    kk = _kk(ctx)
    ws = run_dir / "harbor"
    board = _sh([kk, "board", "--json"], home, cwd=ws, check=False)
    (keep / "board.json").write_text(board.stdout or board.stderr)
    _sh([kk, "run", "end"], home, cwd=ws, check=False)
    _stop_daemon(home)
