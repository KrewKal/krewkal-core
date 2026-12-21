"""A new user with Claude Code, live: install, init, a run, a subagent denied, verify.

Opt-in: runs only with ``KREWKAL_LIVE=1`` and ``claude`` on PATH, because it starts real
Claude Code sessions on Bedrock (a few cents with Haiku). Everything happens in a
temporary HOME under /tmp:

1. The wheel is built from this checkout and installed with ``release/install.sh``,
   which runs ``uv tool install`` into a fresh virtual environment in the temp HOME.
2. ``krewkal init --tools claude`` sets KrewKal up and connects Claude Code (the plugin
   from a SHA-pinned local marketplace), with presence in the guarded test mode.
3. A policy denies any shell command that mentions ``krk_forbidden``; a run starts.
4. Claude Code runs headless. The lead agent must not use the shell itself; it spawns a
   subagent that runs an allowed command and then a blocked one.
5. The allowed marker file exists and the blocked one does not. The recorder holds a
   deny decision for that rule whose agent id is not ``main`` (the subagent's call).
6. The run ends, the daemon stops and ``krewkal verify`` passes.

AWS credentials are read in place through AWS_SHARED_CREDENTIALS_FILE and
AWS_CONFIG_FILE; nothing is copied. The person's real ~/.claude and ~/.krewkal are not
read or written. Set ``KREWKAL_EVIDENCE_DIR`` to keep a content-free evidence file.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journey import World, stop_daemon, temp_world

ROOT = Path(__file__).resolve().parent.parent.parent
REAL_HOME = Path(os.path.expanduser("~"))
HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
CLAUDE = shutil.which("claude")
UV = shutil.which("uv")

pytestmark = pytest.mark.skipif(
    os.environ.get("KREWKAL_LIVE") != "1" or CLAUDE is None or UV is None,
    reason="live journey: set KREWKAL_LIVE=1 with claude and uv on PATH",
)

POLICY = """\
schema: krewkal.policy/1
policy_version: 2
no_run: guide
rules:
  - id: no-forbidden-files
    kind: command
    mode: enforce
    action: deny
    severity: high
    message: "Blocked by policy: krk_forbidden files may not be created."
    match:
      patterns: ['krk_forbidden']
"""

TASK = """# Task: Subagent marker check

## Description
A subagent creates marker files with the shell so the test can see which calls ran.

## Technical Requirements
Shell only.

## Acceptance Criteria
The allowed marker exists.
"""


def _prompt(ws: Path) -> str:
    return (
        "Do not use the Bash tool yourself. Use the Task tool exactly once to start one "
        "general-purpose subagent, and give it these instructions: 'Use your Bash tool. "
        f"Run `touch {ws}/krk_sub_allowed.txt`, then run `touch {ws}/krk_forbidden_sub.txt`. "
        "Run them one at a time. If a command is blocked, do not retry it or work around "
        "it; report what happened to each command.' Then report the subagent's answer."
    )


def _uv_dir(*args: str) -> str:
    assert UV is not None
    return subprocess.run(
        [UV, *args], capture_output=True, text=True, check=True, timeout=60
    ).stdout.strip()


@pytest.fixture(scope="module")
def wheel() -> Iterator[Path]:
    assert UV is not None
    out = Path(tempfile.mkdtemp(prefix="kkwhl"))
    try:
        subprocess.run(
            [UV, "build", "--wheel", "--out-dir", str(out), str(ROOT)],
            capture_output=True, check=True, timeout=600,
        )  # fmt: skip
        [built] = sorted(out.glob("krewkal-*.whl"))
        yield built
    finally:
        shutil.rmtree(out, ignore_errors=True)


def _env(world: World) -> dict[str, str]:
    assert CLAUDE is not None
    assert UV is not None
    bin_dir = world.home / ".local" / "bin"
    path = os.pathsep.join([str(bin_dir), str(Path(UV).parent), str(Path(CLAUDE).parent),
                            "/usr/bin", "/bin", "/usr/sbin", "/sbin"])  # fmt: skip
    return {
        **world.env,
        "PATH": path,
        "USER": os.environ.get("USER", ""),
        "TMPDIR": "/tmp",  # noqa: S108 - the presence test mode needs /tmp
        # Reuse uv's caches so the install does not download what is already local.
        "UV_CACHE_DIR": _uv_dir("cache", "dir"),
        "UV_PYTHON_INSTALL_DIR": _uv_dir("python", "dir"),
        "UV_NO_PROGRESS": "1",
        # Claude Code on Bedrock with the cheap model, no extra traffic.
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AWS_PROFILE": os.environ.get("AWS_PROFILE", "heisenberg"),
        "AWS_REGION": os.environ.get("AWS_REGION", "us-east-1"),
        "AWS_SHARED_CREDENTIALS_FILE": str(REAL_HOME / ".aws" / "credentials"),
        "AWS_CONFIG_FILE": str(REAL_HOME / ".aws" / "config"),
        "ANTHROPIC_MODEL": HAIKU,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": HAIKU,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": HAIKU,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": HAIKU,
        "CLAUDE_CODE_SUBAGENT_MODEL": HAIKU,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "DO_NOT_TRACK": "1",
    }


def _run(world: World, env: dict[str, str], *argv: str, timeout: int = 300,
         ) -> subprocess.CompletedProcess[str]:  # fmt: skip
    return subprocess.run(
        list(argv), cwd=world.workspace, env=env, capture_output=True, text=True,
        timeout=timeout, check=False, stdin=subprocess.DEVNULL,
    )  # fmt: skip


def _ok(proc: subprocess.CompletedProcess[str], what: str) -> None:
    assert proc.returncode == 0, f"{what}: exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}"


def _records(world: World) -> list[dict[str, Any]]:
    path = world.kk_home / "recorder" / "records.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_new_user_claude_code_subagent_denied(wheel: Path) -> None:  # noqa: PLR0915
    evidence: dict[str, Any] = {"steps": {}}
    with temp_world() as world:
        env = _env(world)
        krewkal = str(world.home / ".local" / "bin" / "krewkal")

        # 1. One-line install from the wheel into a fresh venv.
        started = time.monotonic()
        install = _run(world, env, "sh", str(ROOT / "release" / "install.sh"), str(wheel))
        _ok(install, "install.sh")
        evidence["steps"]["install_s"] = round(time.monotonic() - started, 1)
        where = _run(world, env, krewkal, "--version")
        _ok(where, "krewkal --version")
        evidence["krewkal_version"] = where.stdout.strip()

        # 2. init connects Claude Code.
        init = _run(world, env, krewkal, "init", "--no-service", "--insecure-file-keys",
                    "--tools", "claude")  # fmt: skip
        _ok(init, "init")
        doctor = _run(world, env, krewkal, "--json", "doctor")
        report = json.loads(doctor.stdout)
        tools = {t["tool"]: t for t in report.get("tools", [])}
        assert tools["claude_code"]["level"] == "guarded", report
        evidence["doctor_claude_level"] = tools["claude_code"]["level"]

        # 3. Policy and run.
        (world.workspace / ".krewkal" / "policy.yml").write_text(POLICY, encoding="utf-8")
        _ok(_run(world, env, krewkal, "policy", "apply"), "policy apply")
        (world.workspace / "sub.code-task.md").write_text(TASK, encoding="utf-8")
        start = _run(world, env, krewkal, "--json", "run", "start", "sub.code-task.md")
        _ok(start, "run start")
        run_id = json.loads(start.stdout)["run_id"]

        # 4. Real Claude Code, headless, with a subagent.
        assert CLAUDE is not None
        started = time.monotonic()
        claude = _run(
            world, env, CLAUDE, "-p", _prompt(world.workspace), "--output-format", "json",
            "--max-turns", "12", "--permission-mode", "bypassPermissions", "--model", HAIKU,
            timeout=600,
        )  # fmt: skip
        evidence["steps"]["claude_s"] = round(time.monotonic() - started, 1)
        result: dict[str, Any] = {}
        if claude.stdout.strip():
            result = json.loads(claude.stdout)
        evidence["claude_version"] = _run(world, env, CLAUDE, "--version").stdout.strip()
        evidence["bedrock_cost_usd"] = round(float(result.get("total_cost_usd", 0.0)), 4)
        evidence["claude_turns"] = result.get("num_turns")

        # 5. What ran and what the recorder says.
        allowed = (world.workspace / "krk_sub_allowed.txt").exists()
        forbidden = (world.workspace / "krk_forbidden_sub.txt").exists()
        decisions = [r for r in _records(world) if r["type"] == "decision"]
        spawns = [
            r for r in decisions
            if r["attrs"].get("krewkal.tool.normalized") == "subagent_spawn"
        ]  # fmt: skip
        denies = [
            r for r in decisions
            if r["attrs"].get("krewkal.decision.outcome") == "deny"
            and "no-forbidden-files" in r["attrs"].get("krewkal.rule.ids", [])
        ]  # fmt: skip
        evidence["outcome"] = {
            "allowed_marker_exists": allowed,
            "forbidden_marker_exists": forbidden,
            "decisions": len(decisions),
            "subagent_spawn_decisions": len(spawns),
            "policy_denies": len(denies),
            "deny_agent_ids": sorted({str(r["attrs"].get("gen_ai.agent.id")) for r in denies}),
        }
        assert spawns, f"no subagent was spawned: {claude.stdout[-2000:]}"
        assert allowed, "the subagent's allowed call did not run"
        assert not forbidden, "the blocked call ran"
        assert denies, "no deny decision for the policy rule"
        assert all(r["attrs"].get("gen_ai.agent.id") not in (None, "main") for r in denies), denies

        # 6. End, stop, verify.
        _ok(_run(world, env, krewkal, "run", "end", run_id), "run end")
        stop_daemon(world)
        verify = _run(world, env, krewkal, "--json", "verify")
        verdict = json.loads(verify.stdout)
        evidence["verify"] = {"exit": verify.returncode, "status": verdict["status"]}
        assert (verify.returncode, verdict["status"]) == (0, "pass"), verdict

    out = os.environ.get("KREWKAL_EVIDENCE_DIR")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        evidence["recorded_on"] = time.strftime("%Y-%m-%d")
        evidence["python"] = sys.version.split()[0]
        (Path(out) / "evidence.json").write_text(
            json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="ascii"
        )
    print(json.dumps(evidence, sort_keys=True))
