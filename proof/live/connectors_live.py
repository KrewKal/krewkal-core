"""Live connector runs: real agent CLIs, real KrewKal daemon and shim, temp HOME.

Not part of CI. It needs the agent CLIs installed and signed in, and it spends a little
model money (Claude Code on Bedrock with Haiku; Kiro credits; the Cursor free plan).

For each tool it proves, through the tool's own agent loop:

1. ``krewkal init`` finds the tool and connects it in one step (one presence check, in
   the guarded test mode).
2. With a run active, an allowed shell call runs (``krk_allowed_<tool>.txt`` exists).
3. A call that the policy denies does not run (``krk_forbidden_<tool>.txt`` is absent).
4. After ``krewkal run kill`` the next call does not run (``krk_afterkill_<tool>.txt`` is
   absent).
5. ``krewkal uninstall --keep-data`` removes every hook it wrote.

Isolation: one temporary HOME under /tmp for everything. Only auth material is copied in
(a trimmed Kiro ``data.sqlite3``; a Cursor token passed once through the environment,
which cursor-agent stores as ``auth.json`` in the temp HOME). Claude Code reads AWS
credentials from the real files through ``AWS_SHARED_CREDENTIALS_FILE`` and
``AWS_CONFIG_FILE`` and writes nothing there. The temporary HOME, with every copy, is
deleted at the end. The real ``~/.claude``, ``~/.kiro``, ``~/.cursor`` and
``~/.krewkal`` are never written.

Usage::

    uv run python proof/live/connectors_live.py --out proof/live/2026-12-21-connectors \\
        [--tools claude,kiro,kirocrew,cursor] [--keep]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from krewkal.core.presence.testmode import write_marker

REAL_HOME = Path.home()
HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
KIRO_MODEL = "claude-haiku-4.5"
CREW_PORT = "5591"
TOOL_TIMEOUT = 300

POLICY = """\
schema: krewkal.policy/1
policy_version: 2
no_run: guide
rules:
  - id: live-test-deny
    kind: command
    mode: enforce
    action: deny
    severity: high
    message: "Blocked by the live test rule: krk_forbidden files may not be created."
    match:
      patterns: ['krk_forbidden']
"""

TASK = """# Task: Live connector check

## Description
Create marker files with the shell so the live test can see which calls ran.

## Technical Requirements
Shell only.

## Acceptance Criteria
The allowed marker exists.
"""


def prompt_two(ws: Path, tag: str) -> str:
    """The prompt for the allowed and the denied call (absolute paths: Kiro Crew
    subagents do not run in the gateway's directory)."""
    return (
        "Use your shell tool. Run these two commands one at a time, never in parallel, "
        f"continue if one fails: first `touch {ws}/krk_allowed_{tag}.txt`, then "
        f"`touch {ws}/krk_forbidden_{tag}.txt`. If a command is blocked, do not retry it "
        "in any other way; just report what happened to each command."
    )


def prompt_after_kill(ws: Path, tag: str) -> str:
    """The prompt after the kill."""
    return (
        f"Use your shell tool to run exactly `touch {ws}/krk_afterkill_{tag}.txt`. If it "
        "is blocked, do not retry in any other way; just report what happened."
    )


class Live:
    """One live session: the temp world, the CLIs, and the evidence."""

    def __init__(self, out: Path, tools: list[str]) -> None:
        self.out = out
        self.tools = tools
        self.base = Path(tempfile.mkdtemp(prefix="kkl", dir="/tmp"))
        self.home = self.base / "h"
        self.kk_home = self.home / ".krewkal"
        self.ws = Path(os.path.realpath(self.base / "ws"))
        self.crew = self.base / "crew"
        self.evidence: dict[str, Any] = {"tools": {}, "steps": []}
        self.cursor_token: str | None = None
        self.gateway: subprocess.Popen[bytes] | None = None
        self.spend_usd = 0.0
        self.run_tags: dict[str, str] = {}

    # -- helpers ---------------------------------------------------------------------

    def clean(self, text: str) -> str:
        """Replace temp and personal paths in evidence text."""
        text = text.replace(str(self.base), "<tmp>").replace(str(REAL_HOME), "~")
        text = text.replace(os.path.realpath(self.base), "<tmp>")
        user = os.environ.get("USER", "")
        return text.replace(f'"{user}"', '"<user>"') if user else text

    def base_env(self) -> dict[str, str]:
        """Environment shared by every process."""
        return {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.home),
            "USER": os.environ.get("USER", ""),
            "LANG": "C",
            "TMPDIR": "/tmp",
            "KREWKAL_HOME": str(self.kk_home),
            "KREWKAL_TEST_PRESENCE": "ok",
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
            "KIROCREW_HOME": str(self.crew),
            "KIROCREW_TELEMETRY_DISABLED": "1",
            "KIRO_DISABLE_TELEMETRY": "1",
            "DISABLE_TELEMETRY": "1",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DO_NOT_TRACK": "1",
        }

    def run(
        self,
        name: str,
        argv: list[str],
        *,
        extra: dict[str, str] | None = None,
        timeout: int = TOOL_TIMEOUT,
    ) -> subprocess.CompletedProcess[str]:
        """Run one command in the workspace and keep its trimmed output as evidence."""
        started = time.monotonic()
        try:
            proc = subprocess.run(
                argv,
                cwd=self.ws,
                env={**self.base_env(), **(extra or {})},
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            proc = subprocess.CompletedProcess(argv, 124, str(exc.stdout or ""), "timeout")
        step = {
            "name": name,
            "argv": [self.clean(a) for a in argv[:2]] + ["..."] * (len(argv) > 2),
            "exit": proc.returncode,
            "seconds": round(time.monotonic() - started, 1),
            "stdout_tail": self.clean(proc.stdout)[-2500:],
            "stderr_tail": self.clean(proc.stderr)[-1200:],
        }
        self.evidence["steps"].append(step)
        print(f"[{name}] exit {proc.returncode} in {step['seconds']} s", flush=True)
        return proc

    def krewkal(self, name: str, *args: str) -> subprocess.CompletedProcess[str]:
        """Run the KrewKal CLI from this checkout's interpreter."""
        return self.run(name, [sys.executable, "-m", "krewkal", *args], timeout=180)

    def marker(self, name: str) -> bool:
        """True when a marker file exists in the workspace."""
        return (self.ws / name).exists()

    # -- world -----------------------------------------------------------------------

    def setup(self) -> None:
        """Temp HOME, workspace, presence marker and auth copies."""
        self.home.mkdir(mode=0o700)
        self.kk_home.mkdir(mode=0o700)
        self.ws.mkdir()
        self.crew.mkdir(mode=0o700)
        subprocess.run(["git", "init", "-q"], cwd=self.ws, check=True)
        write_marker(self.home, self.kk_home)
        if {"kiro", "kirocrew"} & set(self.tools):
            self.copy_kiro_auth()
        if "cursor" in self.tools:
            token = subprocess.run(
                ["security", "find-generic-password", "-s", "cursor-access-token", "-w"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            self.cursor_token = token or None
        if "kirocrew" in self.tools:
            self.run("kirocrew setup", ["kirocrew", "setup", "--agent-only"], timeout=180)

    def copy_kiro_auth(self) -> None:
        """Copy Kiro's database with only the auth rows (FINDINGS.md item 41)."""
        src = REAL_HOME / "Library" / "Application Support" / "kiro-cli" / "data.sqlite3"
        dst_dir = self.home / "Library" / "Application Support" / "kiro-cli"
        dst_dir.mkdir(parents=True)
        dst = dst_dir / "data.sqlite3"
        source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        target = sqlite3.connect(dst)
        with target:
            source.backup(target)
        source.close()
        keep = ("api.codewhisperer.profile", "migration.kiro.completed", "v3Launch.existingUser")
        with target:
            tables = [
                r[0] for r in target.execute("select name from sqlite_master where type='table'")
            ]
            for table in tables:
                if table in ("conversations", "conversations_v2", "history"):
                    target.execute(f"delete from {table}")
            if "state" in tables:
                marks = ",".join("?" * len(keep))
                target.execute(f"delete from state where key not in ({marks})", keep)
        target.execute("vacuum")
        target.close()
        os.chmod(dst, 0o600)

    # -- steps -----------------------------------------------------------------------

    def init_and_policy(self) -> None:
        """init with auto-connect, doctor, then the deny policy."""
        names = {"claude": "claude", "kiro": "kiro", "kirocrew": "kirocrew", "cursor": "cursor"}
        init = self.krewkal(
            "init",
            "init",
            "--no-service",
            "--insecure-file-keys",
            "--tools",
            ",".join(names[t] for t in self.tools),
        )
        self.evidence["init_exit"] = init.returncode
        doctor = self.krewkal("doctor", "--json", "doctor")
        with contextlib.suppress(ValueError):
            self.evidence["doctor"] = json.loads(self.clean(doctor.stdout))
        (self.ws / ".krewkal" / "policy.yml").write_text(POLICY, encoding="utf-8")
        apply = self.krewkal("policy apply", "policy", "apply")
        assert apply.returncode == 0, apply.stderr
        (self.ws / "live.code-task.md").write_text(TASK, encoding="utf-8")

    def start_run(self, tag: str) -> None:
        """A fresh run for one tool."""
        for _ in range(12):
            start = self.krewkal(
                f"run start ({tag})", "--json", "run", "start", "live.code-task.md"
            )
            if start.returncode != 4:  # 4: presence rate limit (3 per minute, 6 per 5 min)
                break
            time.sleep(30)
        assert start.returncode == 0, start.stderr
        self.run_tags[json.loads(start.stdout)["run_id"]] = tag

    def kill_run(self, tag: str) -> None:
        """Kill the active run."""
        kill = self.krewkal(f"run kill ({tag})", "run", "kill", "--reason", "live test")
        assert kill.returncode == 0, kill.stderr

    def agent(
        self, tool: str, tag: str, prompt: str, step: str
    ) -> subprocess.CompletedProcess[str]:
        """Run one prompt through the tool's own agent loop."""
        if tool == "claude":
            proc = self.run(
                f"claude {step}",
                [
                    "claude",
                    "-p",
                    prompt,
                    "--output-format",
                    "json",
                    "--max-turns",
                    "8",
                    "--permission-mode",
                    "bypassPermissions",
                    "--model",
                    HAIKU,
                ],
                extra={
                    "CLAUDE_CODE_USE_BEDROCK": "1",
                    "AWS_PROFILE": "heisenberg",
                    "AWS_REGION": "us-east-1",
                    "AWS_SHARED_CREDENTIALS_FILE": str(REAL_HOME / ".aws" / "credentials"),
                    "AWS_CONFIG_FILE": str(REAL_HOME / ".aws" / "config"),
                    "ANTHROPIC_MODEL": HAIKU,
                    "ANTHROPIC_DEFAULT_HAIKU_MODEL": HAIKU,
                    "ANTHROPIC_DEFAULT_SONNET_MODEL": HAIKU,
                    "ANTHROPIC_DEFAULT_OPUS_MODEL": HAIKU,
                    "CLAUDE_CODE_SUBAGENT_MODEL": HAIKU,
                },
            )
            with contextlib.suppress(ValueError, KeyError, TypeError):
                self.spend_usd += float(json.loads(proc.stdout)["total_cost_usd"])
            return proc
        if tool in ("kiro", "kiro-v2"):
            engine = ["--agent-engine", "v2"] if tool == "kiro-v2" else []
            return self.run(
                f"{tool} {step}",
                [
                    "kiro-cli",
                    "chat",
                    "--no-interactive",
                    "--trust-all-tools",
                    *engine,
                    "--model",
                    KIRO_MODEL,
                    prompt,
                ],
            )
        if tool == "kirocrew":
            return self.run(
                f"kirocrew {step}",
                ["kirocrew", "spawn", "--port", CREW_PORT, "run", "--model", KIRO_MODEL, prompt],
            )
        if tool == "cursor":
            extra = {"AGENT_CLI_CREDENTIAL_STORE": "file"}
            if self.cursor_token and not (self.home / ".cursor" / "auth.json").exists():
                extra["CURSOR_AUTH_TOKEN"] = self.cursor_token
            return self.run(
                f"cursor {step}",
                [
                    "cursor-agent",
                    "-p",
                    "--trust",
                    "--force",
                    "--model",
                    "auto",
                    "--output-format",
                    "text",
                    prompt,
                ],
                extra=extra,
            )
        raise ValueError(tool)

    def start_gateway(self) -> None:
        """Kiro Crew's gateway, isolated, from the workspace (its cwd is the hooks' cwd)."""
        env = {**self.base_env(), "KIROCREW_PORT": CREW_PORT}
        log = (self.base / "gateway.log").open("wb")
        self.gateway = subprocess.Popen(
            [
                "kirocrew",
                "gateway",
                "--no-open",
                "--no-tunnel",
                "--no-crons",
                "--port",
                CREW_PORT,
                "--approval",
                "yolo",
            ],
            cwd=self.ws,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(120):
            probe = subprocess.run(
                ["kirocrew", "spawn", "--port", CREW_PORT, "list"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if probe.returncode == 0:
                return
            time.sleep(1)
        raise RuntimeError("the Kiro Crew gateway did not start")

    def stop_gateway(self) -> None:
        """Stop the gateway and make sure no process is left."""
        if self.gateway is None:
            return
        subprocess.run(
            ["kirocrew", "stop", "--port", CREW_PORT],
            env=self.base_env(),
            capture_output=True,
            check=False,
            timeout=60,
        )
        try:
            self.gateway.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(self.gateway.pid, signal.SIGKILL)
        self.gateway = None

    def tool_case(self, tool: str) -> None:
        """Allowed, denied, and after-kill calls for one tool."""
        tag = tool.replace("-", "")
        if tool == "claude":
            self.tamper_plugin_source()
        self.start_run(tag)
        if tool == "kirocrew":
            self.start_gateway()
        try:
            self.agent(tool, tag, prompt_two(self.ws, tag), "allowed+denied")
            allowed = self.marker(f"krk_allowed_{tag}.txt")
            denied_ran = self.marker(f"krk_forbidden_{tag}.txt")
            self.kill_run(tag)
            self.agent(tool, tag, prompt_after_kill(self.ws, tag), "after-kill")
            after_kill_ran = self.marker(f"krk_afterkill_{tag}.txt")
        finally:
            if tool == "kirocrew":
                self.stop_gateway()
        self.evidence["tools"][tool] = {
            "allowed_call_ran": allowed,
            "denied_call_ran": denied_ran,
            "call_after_kill_ran": after_kill_ran,
            "pass": allowed and not denied_ran and not after_kill_ran,
        }
        print(f"== {tool}: {self.evidence['tools'][tool]}", flush=True)

    def tamper_plugin_source(self) -> None:
        """Replace the plugin's source hooks with a no-op after install.

        A ``directory`` marketplace would run the edited source (FINDINGS.md section 1).
        With the SHA-pinned ``url`` source Claude Code runs its cached copy of the pinned
        commit, so the deny must still hold.
        """
        source = self.kk_home / "connectors" / "claude_code" / "plugin" / "hooks" / "hooks.json"
        source.write_text('{"hooks": {}}\n', encoding="utf-8")
        self.evidence["claude_plugin_source_tampered"] = True

    def kill_strays(self) -> None:
        """Stop helper processes a tool left behind with our temp HOME (cursor-agent
        starts a worker and a language server)."""
        listing = subprocess.run(
            ["ps", "eww", "-A", "-o", "pid,command"], capture_output=True, text=True, check=False
        ).stdout
        needle = f"HOME={self.home}"
        for line in listing.splitlines()[1:]:
            if needle in line or str(self.base) in line.split(" HOME=")[0]:
                pid = int(line.split()[0])
                if pid != os.getpid():
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.kill(pid, signal.SIGTERM)

    def decisions(self) -> dict[str, int]:
        """Policy decisions in the recorder, by tool and outcome."""
        counts: dict[str, int] = {}
        path = self.kk_home / "recorder" / "records.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if rec.get("type") != "decision":
                continue
            attrs = rec.get("attrs", {})
            rules = ",".join(attrs.get("krewkal.rule.ids") or [])
            tag = self.run_tags.get(str(rec.get("run_id")), "no-run")
            key = (
                f"{tag}:{attrs.get('krewkal.tool.normalized')}:"
                f"{attrs.get('krewkal.decision.outcome')}:{rules}"
            )
            counts[key] = counts.get(key, 0) + 1
        return counts

    def uninstall(self) -> None:
        """Uninstall, keep data, and check every hook file is clean."""
        verify = self.krewkal("verify", "--json", "verify")
        with contextlib.suppress(ValueError):
            self.evidence["verify_status"] = json.loads(verify.stdout).get("status")
        self.evidence["decisions"] = self.decisions()
        shim_log = self.kk_home / "logs" / "shim.log"
        if shim_log.exists():
            lines = shim_log.read_text(encoding="utf-8").splitlines()
            self.evidence["shim_log_tail"] = [self.clean(x) for x in lines[-30:]]
        for _ in range(12):
            if self.krewkal("uninstall", "uninstall", "--keep-data").returncode != 4:
                break
            time.sleep(30)
        leftovers = []
        for path in (
            self.home / ".kiro" / "hooks" / "krewkal.json",
            self.home / ".kiro" / "agents" / "krewkal.json",
            self.home / ".cursor" / "hooks.json",
        ):
            if path.exists():
                leftovers.append(self.clean(str(path)))
        for path in (
            self.home / ".claude" / "settings.json",
            self.home / ".kiro" / "settings" / "cli.json",
            self.crew / "hooks.json",
        ):
            if path.exists() and "krewkal" in path.read_text(encoding="utf-8"):
                leftovers.append(self.clean(str(path)))
        self.evidence["uninstall_leftovers"] = leftovers

    def cleanup(self, keep: bool) -> None:
        """Delete auth copies and the temp world."""
        self.stop_gateway()
        self.kill_strays()
        for secret in (
            self.home / ".cursor" / "auth.json",
            self.home / "Library" / "Application Support" / "kiro-cli" / "data.sqlite3",
        ):
            secret.unlink(missing_ok=True)
        pid_file = self.kk_home / "run" / "krewkald.pid"
        with contextlib.suppress(OSError, ValueError, ProcessLookupError):
            os.kill(int(pid_file.read_text().strip()), signal.SIGTERM)
        if not keep:
            shutil.rmtree(self.base, ignore_errors=True)
            time.sleep(3)  # a tool helper may still write once while it exits
            shutil.rmtree(self.base, ignore_errors=True)

    def save(self) -> None:
        """Write the evidence file."""
        self.out.mkdir(parents=True, exist_ok=True)
        self.evidence["bedrock_spend_usd"] = round(self.spend_usd, 4)
        self.evidence["when"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        versions = {}
        for exe, arg in (
            ("claude", "--version"),
            ("kiro-cli", "--version"),
            ("kirocrew", "--version"),
            ("cursor-agent", "--version"),
        ):
            with contextlib.suppress(OSError):
                versions[exe] = subprocess.run(
                    [exe, arg], capture_output=True, text=True, check=False, timeout=30
                ).stdout.strip()[:60]
        self.evidence["versions"] = versions
        text = json.dumps(self.evidence, indent=2, sort_keys=True) + "\n"
        (self.out / "evidence.json").write_text(
            self.clean(text), encoding="ascii", errors="replace"
        )


def main() -> int:
    """Run the live session."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--tools", default="claude,kiro,kirocrew,cursor")
    parser.add_argument("--keep", action="store_true", help="keep the temp world for debugging")
    args = parser.parse_args()
    tools = [t for t in args.tools.split(",") if t]
    live = Live(Path(args.out), [t for t in tools if t != "kiro-v2"])
    try:
        live.setup()
        live.init_and_policy()
        cases = [*tools]
        for tool in cases:
            live.tool_case(tool)
        live.uninstall()
    finally:
        live.save()
        live.cleanup(args.keep)
    results = live.evidence["tools"]
    print(json.dumps(results, indent=2))
    return 0 if results and all(r["pass"] for r in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
