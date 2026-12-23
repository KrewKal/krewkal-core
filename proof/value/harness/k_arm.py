"""Arm K: KrewKal 2.0 as `krewkal init` and `krewkal connect claude` set it up (PROTOCOL.md section 3).

Brought in line with origin/main on 2026-12-23 (PROTOCOL.md 11.9): the first version was
written against the contracts before the board, the MCP server, `connect`, lesson injection
(ADR 0024), the default task (ADR 0023) and ADR 0028 merged, and never ran.

What it does:
1. Builds KrewKal from origin/main into $KKVB_ROOT/kk-venv (never from a developer checkout).
2. Per run, in a fresh temp HOME and in the run's own workspace (approved lessons reach only
   runs of the workspace they were kept in, ADR 0024 decision 2, and the workspace is
   identified by its path, so a template home seeded elsewhere would deliver nothing):
   a. `krewkal init --no-service --insecure-file-keys --no-connect <ws>` (starts the daemon,
      applies the starter policy);
   b. a seeding run: `krewkal run start` on a seed task file, one `keep` per pool lesson
      through `krewkal mcp` (text identical to arm C), `krewkal approve` for each, then
      `krewkal run end`. Presence is in KrewKal's guarded test mode, as in the repo's own
      e2e tests (tests/e2e/journey.py, tests/e2e/test_lesson_injection.py);
   c. `krewkal run start` on a task file holding the ticket, then `krewkal connect claude
      --scope user`; the hooks and MCP entry it writes are handed to the runner unchanged.
3. After the agent exits: saves `krewkal board --json`, the approved-lesson list and
   `krewkal report --json --run`, then ends the run and stops the daemon.

Presence prompt limit: the daemon allows 6 presence prompts per 5 minutes (threat model X7,
`MAX_TOTAL_PROMPTS` in krewkal.core.presence_gate), held in the daemon's memory. Seeding needs
one prompt per lesson (335), which a person would spread over hours. The harness stops the
daemon and starts it again with `krewkal init` (no prompt: the policy is already approved)
after every 6 prompts. That changes only how fast the seeding goes, not what any agent sees.

Isolation: every HOME and KREWKAL_HOME is under $KKVB_ROOT. The real ~/.krewkal, ~/.claude*
and ~/.claude.json and the OS keychain are never read or written (the `keyring` null backend,
as in the repo's e2e tests, makes KrewKal keep its keys in 0600 files in the temp home).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

CORE_REPO = Path(os.environ.get("KKVB_CORE_REPO", str(Path(__file__).resolve().parents[3])))
NEEDED = {  # command -> what the K arm uses it for
    "init": "create the KrewKal home and start the daemon",
    "run": "start and end the runs",
    "connect": "write the Claude Code hooks and MCP entry",
    "mcp": "seed lessons with keep",
    "approve": "promote the seeded lessons",
    "board": "save the board after each run",
    "report": "save the run's injection and board counts",
}
PROMPTS_PER_DAEMON = 6  # krewkal.core.presence_gate.MAX_TOTAL_PROMPTS
KEEP_CHUNK = 40  # keeps per MCP session (one agent identity), well under the per-agent caps


class NotReady(RuntimeError):
    pass


def _kk(ctx: dict[str, Any]) -> str:
    return str(ctx["krewkal"])


def _claude_bin() -> str:
    """A folder holding only a link to the `claude` the runner uses, so `krewkal connect
    claude` finds Claude Code without putting the rest of the user's bin folder (which may
    hold an installed krewkal) on PATH."""
    target = os.environ.get("KKVB_CLAUDE") or shutil.which("claude") or ""
    folder = Path(os.environ.get("KKVB_ROOT", "/private/tmp/kkvb")) / "claude-bin"
    folder.mkdir(parents=True, exist_ok=True)
    link = folder / "claude"
    if target and not link.exists():
        with contextlib.suppress(FileExistsError):
            link.symlink_to(target)
    return str(folder)


def _env(home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "KREWKAL_HOME": str(home / ".krewkal"),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "KREWKAL_TEST_PRESENCE": "ok",
        # No OS keychain in a temp HOME: without this the macOS keychain blocks the daemon on
        # a login-keychain dialog. Same backend as tests/e2e/journey.py.
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "PATH": f"{_claude_bin()}:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
        "NO_COLOR": "1",
        "LANG": "C",
    }


def _sh(  # noqa: PLR0917
    argv: list[str],
    home: Path,
    cwd: Path | None = None,
    inp: str | None = None,
    check: bool = True,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    p = subprocess.run(  # noqa: S603
        argv,
        cwd=cwd,
        env=_env(home),
        input=inp,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and p.returncode != 0:
        raise NotReady(
            f"{' '.join(argv[1:4])} failed ({p.returncode}): {p.stderr[-800:]} {p.stdout[-400:]}"
        )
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
        if not re.search(r"\bclaude(_code|-code)?\b", h):
            missing.append("`krewkal connect claude`")
    if "init" in cmds and "--no-connect" not in _sh([str(kk), "init", "--help"], home).stdout:
        missing.append("`krewkal init --no-connect`")
    return missing


def task_file(task: dict[str, Any]) -> str:
    return (
        f'---\nkrewkal:\n  version: 1\n  channels: ["board"]\n  deadline: 1h\n---\n'
        f"# Task: {task['id']} {task['title']}\n\n## Description\n{task['summary']}\n\n"
        f"## Technical Requirements\n- Part 1: {task['part1']}\n- Part 2: {task['part2']}\n"
        f"- Part 3: {task['part3']}\n\n## Acceptance Criteria\n"
        f"- `python3 tools/check.py {task['module']}` passes.\n"
    )


SEED_TASK = (
    "# Task: Seed the team lessons\n\n## Description\nKeep the team's lessons for this repo.\n\n"
    "## Technical Requirements\n- none\n\n## Acceptance Criteria\n- every lesson kept\n"
)


def _task_path(ws: Path, name: str) -> Path:
    """Task files must be inside the workspace. They go where KrewKal writes its own default
    task (`.krewkal/tasks/`, krewkal.cli.default_task), which grading already leaves out
    (PROTOCOL.md 11.6.3)."""
    folder = ws / ".krewkal" / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{name}.code-task.md"


class Daemon:
    """The temp home's daemon, restarted after every PROMPTS_PER_DAEMON presence prompts."""

    def __init__(self, kk: str, home: Path, ws: Path) -> None:
        self.kk, self.home, self.ws = kk, home, ws
        self.prompts = 0
        self.restarts = 0

    def init(self) -> None:
        _sh(
            [self.kk, "init", "--no-service", "--insecure-file-keys", "--no-connect", str(self.ws)],
            self.home,
            cwd=self.ws,
        )

    def kill_strays(self) -> None:
        """Stop any daemon still serving this home path from an earlier attempt: it would keep
        writing into the new home's recorder chain."""
        p = subprocess.run(  # noqa: S603
            ["/usr/bin/pgrep", "-f", f"--home {self.home / '.krewkal'}( |$)"],
            capture_output=True,
            text=True,
            check=False,
        )
        for pid in p.stdout.split():
            with contextlib.suppress(ProcessLookupError, ValueError):
                os.kill(int(pid), signal.SIGKILL)

    def stop(self) -> None:
        pid_file = self.home / ".krewkal" / "run" / "krewkald.pid"
        try:
            pid = int(pid_file.read_text().strip())
        except (OSError, ValueError):
            return
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)

    def prompt(self, argv: list[str], inp: str | None = None, check: bool = True) -> Any:
        """Run a command that needs one presence prompt, restarting the daemon first if needed."""
        if self.prompts >= PROMPTS_PER_DAEMON:
            self.stop()
            self.init()
            self.prompts = 0
            self.restarts += 1
        self.prompts += 1
        return _sh([self.kk, *argv], self.home, cwd=self.ws, inp=inp, check=check)


def _mcp_session(
    kk: str, home: Path, cwd: Path, agent: str, calls: list[tuple[str, dict[str, Any]]]
) -> list[dict[str, Any]]:
    """One stdio session with `krewkal mcp`: initialize, then each tools/call in order."""
    msgs: list[dict[str, Any]] = [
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
        [kk, "mcp", "--tool", "claude_code", "--session-id", f"sess-{agent}", "--agent-id", agent],
        home,
        cwd=cwd,
        inp="".join(json.dumps(m) + "\n" for m in msgs),
        timeout=300,
    )
    out = [json.loads(ln) for ln in p.stdout.splitlines() if ln.strip().startswith("{")]
    return sorted(
        (o for o in out if isinstance(o.get("id"), int) and o["id"] > 0), key=lambda o: o["id"]
    )


def prepare_bench(root: Path, lessons: list[dict[str, str]]) -> dict[str, Any]:
    kk = Path(os.environ["KKVB_KREWKAL"]) if os.environ.get("KKVB_KREWKAL") else build(root)
    missing = preflight(kk, root / "k-preflight" / "home")
    if missing:
        raise NotReady("KrewKal on origin/main lacks: " + "; ".join(missing))
    return {"krewkal": str(kk), "lessons": lessons}


def seed(d: Daemon, run_dir: Path, lessons: list[dict[str, str]]) -> dict[str, Any]:
    """Seeding run in the run's own workspace: keep every pool lesson, approve each, end."""
    tf = _task_path(d.ws, "seed")
    tf.write_text(SEED_TASK)
    d.prompt(["--json", "run", "start", str(tf)], inp="y\n")
    calls = [
        (
            "keep",
            {
                "title": les["id"],
                "sections": {"key_facts": [les["text"]]},
                "paths": [f"harbor/{les['module']}/**"],
            },
        )
        for les in lessons
    ]
    status = _mcp_session(d.kk, d.home, d.ws, "seed-status", [("run_status", {})])
    task_id = status[0]["result"]["structuredContent"]["task_id"]
    ids: list[str] = []
    refused: list[str] = []
    for i in range(0, len(calls), KEEP_CHUNK):
        chunk = [(n, {"task_id": task_id, **a}) for n, a in calls[i : i + KEEP_CHUNK]]
        replies = _mcp_session(d.kk, d.home, d.ws, f"seed-{i // KEEP_CHUNK}", chunk)
        if len(replies) != len(chunk):
            raise NotReady(f"keep chunk {i}: {len(replies)} replies for {len(chunk)} calls")
        for (_, args), r in zip(chunk, replies, strict=True):
            sc = r.get("result", {}).get("structuredContent", {}) or {}
            if r.get("result", {}).get("isError") or not sc.get("lesson_id"):
                refused.append(f"{args['title']}: {json.dumps(r)[:300]}")
            else:
                ids.append(sc["lesson_id"])
    if refused:
        raise NotReady(f"{len(refused)} keeps refused, first: {refused[0]}")
    for lid in ids:
        d.prompt(["approve", lid], inp="y\n")
    d.prompt(["run", "end"])
    # every `approve` above exited 0 (checked), so all kept lessons are approved
    return {"kept": len(ids), "approved": len(ids)}


def prepare_run(
    ctx: dict[str, Any], home: Path, ws: Path, task: dict[str, Any], run_dir: Path
) -> dict[str, Any]:
    import grade as G  # noqa: N812, F401  (keeps the import order of the old harness)

    kk = _kk(ctx)
    t0 = time.monotonic()
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    kh = home / ".krewkal"
    kh.mkdir(mode=0o700, parents=True, exist_ok=True)
    kh.chmod(0o700)  # main refuses a KrewKal home that isn't private
    home.chmod(0o700)
    py = Path(kk).parent / "python"
    subprocess.run(  # noqa: S603
        [
            str(py),
            "-I",
            "-c",
            "import sys; from pathlib import Path; "
            "from krewkal.core.presence.testmode import write_marker; "
            "write_marker(Path(sys.argv[1]), Path(sys.argv[2]))",
            str(home),
            str(kh),
        ],
        check=True,
        env=_env(home),
    )
    d = Daemon(kk, home, ws)
    d.kill_strays()
    try:
        return _prepare(ctx, d, home, ws, task, run_dir, t0)
    except BaseException:
        d.stop()
        d.kill_strays()
        raise


def _prepare(  # noqa: PLR0917
    ctx: dict[str, Any],
    d: Daemon,
    home: Path,
    ws: Path,
    task: dict[str, Any],
    run_dir: Path,
    t0: float,
) -> dict[str, Any]:
    kh = home / ".krewkal"
    d.init()
    d.prompts = 1  # init applied the starter policy: one prompt
    seeded = seed(d, run_dir, ctx["lessons"])
    tf = _task_path(ws, task["id"])
    tf.write_text(task_file(task))
    d.prompt(["--json", "run", "start", str(tf)], inp="y\n")
    d.prompt(["connect", "claude", "--scope", "user"], inp="y\n")
    # On main, `connect claude` installs a Claude Code plugin (hooks, MCP server and skill) from
    # a local marketplace and enables it in the user settings. The runner writes these settings
    # back unchanged and Claude Code loads the plugin from $CLAUDE_CONFIG_DIR/plugins.
    settings_p = home / ".claude" / "settings.json"
    settings = json.loads(settings_p.read_text()) if settings_p.exists() else {}
    installed = home / ".claude" / "plugins" / "installed_plugins.json"
    plugins = json.loads(installed.read_text()).get("plugins", {}) if installed.exists() else {}
    entry = (plugins.get("krewkal@krewkal-local") or [{}])[0]
    plugin_dir = Path(entry.get("installPath", "/nonexistent"))
    hooks_p, mcp_p = plugin_dir / "hooks" / "hooks.json", plugin_dir / ".mcp.json"
    if not settings.get("enabledPlugins", {}).get("krewkal@krewkal-local") or not (
        hooks_p.exists() and mcp_p.exists()
    ):
        raise NotReady("connect did not install and enable the KrewKal plugin in the temp home")
    hook_events = sorted(json.loads(hooks_p.read_text()).get("hooks", {}))
    names = list(json.loads(mcp_p.read_text()).get("mcpServers", {}))
    # Claude Code names plugin MCP tools mcp__plugin_<plugin>_<server>__<tool>.
    allowed = [f"mcp__plugin_krewkal_{n}" for n in names]
    # Every arm runs with --strict-mcp-config (section 6), which also turns off MCP servers that
    # come from plugins: in the first smoke run the board tools were missing (a subagent loaded
    # the KrewKal skill and searched for them in vain). So the plugin's own MCP entry, byte for
    # byte, is passed through --mcp-config; Claude Code then names the tools mcp__krewkal__*.
    mcp: dict[str, Any] = {"mcpServers": json.loads(mcp_p.read_text())["mcpServers"]}
    allowed += [f"mcp__{n}" for n in names]
    (run_dir / "k-prep.json").write_text(
        json.dumps(
            {
                **seeded,
                "daemon_restarts": d.restarts,
                "prep_s": round(time.monotonic() - t0, 1),
                "mcp_servers": names,
                "hook_events": hook_events,
                "plugin_dir": str(plugin_dir),
            }
        )
    )
    ctx.setdefault("daemons", {})[str(home)] = d
    return {
        "settings": settings,
        "mcp": mcp,
        "env": {
            "KREWKAL_HOME": str(kh),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        },
        "allowed": allowed,
    }


def finish_run(ctx: dict[str, Any], home: Path, run_dir: Path, keep: Path) -> None:
    kk = _kk(ctx)
    ws = run_dir / "harbor"
    with contextlib.suppress(OSError):
        shutil.copy(run_dir / "k-prep.json", keep / "k-prep.json")
    board = _sh([kk, "--json", "board"], home, cwd=ws, check=False)
    (keep / "board.json").write_text(board.stdout or board.stderr)
    lessons = _sh([kk, "--json", "board", "--lessons", "all"], home, cwd=ws, check=False)
    (keep / "lessons.json").write_text(lessons.stdout or lessons.stderr)
    status = _sh([kk, "--json", "run", "status"], home, cwd=ws, check=False)
    run_id = ""
    with contextlib.suppress(ValueError):
        run_id = json.loads(status.stdout).get("run_id", "")
    rep = _sh(
        [kk, "--json", "report", *(["--run", run_id] if run_id else [])], home, cwd=ws, check=False
    )
    (keep / "report.json").write_text(rep.stdout or rep.stderr)
    d = ctx.get("daemons", {}).pop(str(home), None) or Daemon(kk, home, ws)
    end = d.prompt(["run", "end"], check=False)
    if end.returncode != 0:
        _sh([kk, "run", "kill"], home, cwd=ws, check=False)
    (keep / "run-end.txt").write_text(
        f"{end.returncode}\n{end.stdout[-2000:]}\n{end.stderr[-2000:]}"
    )
    d.stop()
    d.kill_strays()
