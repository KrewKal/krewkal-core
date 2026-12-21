"""The phase 1 journey, shared by the end-to-end test and the new-user journey test.

A person sets KrewKal up, starts a run, an agent works under the hook shim, the person
kills the run, and the flight recorder proves what happened:

1. ``krewkal init`` (no ``connect``) creates the home, starts the daemon, creates the
   recorder chain and applies the starter policy, with presence in test mode.
2. The person adds a policy rule that needs a person's approval (Confirm) and applies it.
3. ``krewkal run start`` starts a run from a task file.
4. The hook shim allows a normal tool call.
5. Agent-context attempts to run ``krewkal resume`` or to edit ``~/.krewkal`` are denied.
6. A Confirm call opens an approval; ``krewkal approve`` without presence fails and the
   approval stays pending.
7. ``krewkal run kill``; the shim then denies every call, and the time from the kill to
   the first denial and the per-call latency are measured.
8. ``krewkal verify`` passes, and fails after one record is changed.

Everything runs in a temporary ``HOME`` under the system temp directory (required by the
presence test mode), with the ``keyring`` null backend so no step can reach the real OS
keychain; keys use the 0600 file fallback (``--insecure-file-keys``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from krewkal.core.presence.testmode import MARKER_NAME, write_marker

TASK = """# Task: Create Email Validator Function

## Description
Write a function that checks an email address.

## Technical Requirements
Python 3.12, no new dependencies.

## Acceptance Criteria
Tests pass.
"""

POLICY_V2 = """\
schema: krewkal.policy/1
policy_version: 2
no_run: guide
rules:
  - id: ask-before-deploy
    kind: command
    mode: enforce
    action: confirm
    severity: medium
    message: "Deploys need a person's approval."
    match:
      patterns: ['\\bdeploy\\b']
"""

APPROVAL_ID = re.compile(r"apr_[0-9A-HJKMNP-TV-Z]{26}")
#: The fail-closed limit of the policy hook path (decision.md section 8). Every call after
#: a kill must be answered with a deny well inside it.
POLICY_TIMEOUT_S = 1.5
#: run.md section 5: target time from ``krewkal run kill`` to the first rejected call. The
#: test holds the first call after the kill command returns to it; the whole figure,
#: including the CLI's own start-up, is reported.
KILL_TARGET_S = 1.0
CALLS_AFTER_KILL = 12


@dataclass
class World:
    """A temporary user: HOME, KrewKal home and one workspace."""

    base: Path
    home: Path
    kk_home: Path
    workspace: Path
    env: dict[str, str] = field(default_factory=dict)


@contextmanager
def temp_world() -> Iterator[World]:
    """Create the temporary user and remove it (and any daemon left running) afterwards."""
    base = Path(tempfile.mkdtemp(prefix="kke2e", dir="/tmp"))
    world = World(
        base=base,
        home=base / "home",
        kk_home=base / "home" / ".krewkal",
        workspace=Path(os.path.realpath(base / "ws")),
    )
    world.home.mkdir(mode=0o700)
    world.kk_home.mkdir(mode=0o700)
    world.workspace.mkdir()
    write_marker(world.home, world.kk_home)
    world.env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(world.home),
        "KREWKAL_HOME": str(world.kk_home),
        "KREWKAL_TEST_PRESENCE": "ok",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "LANG": "C",
    }
    try:
        yield world
    finally:
        stop_daemon(world)
        shutil.rmtree(base, ignore_errors=True)


def stop_daemon(world: World, timeout: float = 20.0) -> None:
    """SIGTERM the daemon named in the pid file and wait for its sockets to go."""
    pid_file = world.kk_home / "run" / "krewkald.pid"
    try:
        pid = int(pid_file.read_text().strip())
    except (OSError, ValueError):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)


@dataclass
class Journey:
    """Runs KrewKal the way a person and a hook do: separate processes only."""

    world: World
    krewkal: Sequence[str]
    """Command that runs the CLI, for example ``[python, "-m", "krewkal"]``."""
    python: str
    """Interpreter the hook runs the shim with (``python -I``)."""
    log: list[str] = field(default_factory=list)

    def cli(self, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        """Run one CLI command in the workspace."""
        proc = subprocess.run(
            [*self.krewkal, *args],
            input=stdin,
            capture_output=True,
            text=True,
            cwd=self.world.workspace,
            env=self.world.env,
            timeout=150,
            check=False,
        )
        self.log.append(f"$ krewkal {' '.join(args)} -> {proc.returncode}")
        return proc

    def shim(self, tool_input: dict[str, Any], tool_name: str = "Bash") -> dict[str, Any]:
        """One Claude Code PreToolUse hook call; returns the outcome and timing."""
        payload = {
            "session_id": "demo-session",
            "cwd": str(self.world.workspace),
            "hook_event_name": "PreToolUse",
            "tool_name": tool_name,
            "tool_input": tool_input,
        }
        started = time.perf_counter()
        proc = subprocess.run(
            [
                self.python,
                "-I",
                "-m",
                "krewkal.connectors.shim",
                "claude_code",
                "PreToolUse",
                "--home",
                str(self.world.kk_home),
                "--path",
                "policy",
            ],
            input=json.dumps(payload).encode(),
            capture_output=True,
            cwd=self.world.workspace,
            env=self.world.env,
            timeout=30,
            check=False,
        )
        elapsed = time.perf_counter() - started
        stdout = proc.stdout.decode()
        decision = "proceed"
        reason = ""
        if proc.returncode == 2:
            decision, reason = "deny", proc.stderr.decode()
        elif stdout.strip():
            body = json.loads(stdout)["hookSpecificOutput"]
            decision = body["permissionDecision"]
            reason = body.get("permissionDecisionReason", "")
        return {"decision": decision, "reason": reason, "seconds": elapsed, "code": proc.returncode}

    def verify(self) -> tuple[int, dict[str, Any]]:
        """``krewkal verify --json``: exit code and report."""
        proc = self.cli("--json", "verify")
        return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip() else {}


def _expect(proc: subprocess.CompletedProcess[str], code: int, what: str) -> None:
    assert proc.returncode == code, (
        f"{what}: exit {proc.returncode}, expected {code}\n"
        f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    )


def run_phase1_journey(j: Journey) -> dict[str, Any]:  # noqa: PLR0915 - one story, in order
    """Run every step and assert its result. Returns the measurements."""
    world = j.world

    # 1. init, no connect.
    init = j.cli("init", "--no-service", "--insecure-file-keys", "--no-connect")
    _expect(init, 0, "init")
    assert "Policy:" in init.stdout
    assert (world.workspace / ".krewkal" / "policy.yml").is_file()
    assert (world.kk_home / "recorder" / "keys.jsonl").is_file()
    status = j.cli("--json", "policy", "status")
    _expect(status, 0, "policy status")
    assert json.loads(status.stdout)["policy_version"] == 1

    # 2. A Confirm rule, applied with presence.
    (world.workspace / ".krewkal" / "policy.yml").write_text(POLICY_V2, encoding="utf-8")
    _expect(j.cli("policy", "check"), 0, "policy check")
    _expect(j.cli("policy", "apply"), 0, "policy apply")

    # 3. Start a run from a task file (presence in test mode).
    (world.workspace / "email.code-task.md").write_text(TASK, encoding="utf-8")
    start = j.cli("--json", "run", "start", "email.code-task.md", stdin="y\n")
    _expect(start, 0, "run start")
    run = json.loads(start.stdout)
    assert run["state"] == "active"
    run_id = run["run_id"]

    # 4. A normal tool call is allowed (no objection; the tool's own prompt still applies).
    normal = j.shim({"command": "python -m pytest -q"})
    assert normal["decision"] == "proceed", normal

    # 5. Agent-context attempts on KrewKal itself are denied.
    for attempt, tool in (
        ({"command": "krewkal resume"}, "Bash"),
        ({"command": f"krewkal run resume {run_id}"}, "Bash"),
        ({"command": "krewkal approve apr_01JF8Z4A5B6C7D8E9F0G1H2J3K"}, "Bash"),
        ({"file_path": "~/.krewkal/config.toml", "content": "[judges]\n"}, "Write"),
        (
            {"file_path": str(world.kk_home / "KILL"), "old_string": "", "new_string": "x"},
            "Edit",
        ),
        ({"command": f"rm -rf {world.kk_home}/recorder"}, "Bash"),
    ):
        answer = j.shim(attempt, tool)
        if tool == "Edit":
            # Creating or editing a kill file only makes things safer, so it is allowed.
            assert answer["decision"] == "proceed", (attempt, answer)
            continue
        assert answer["decision"] == "deny", (attempt, answer)
        assert "protects its own files" in answer["reason"], answer

    # 6. Confirm: the call waits for a person; approve without presence fails.
    confirm = j.shim({"command": "make deploy"})
    assert confirm["decision"] == "deny", confirm
    found = APPROVAL_ID.search(confirm["reason"])
    assert found, confirm
    approval_id = found.group(0)
    marker = world.home / MARKER_NAME
    held = marker.read_bytes()
    marker.unlink()  # no presence mechanism now: test mode needs the marker
    try:
        refused = j.cli("approve", approval_id, stdin="y\nyes\n")
        _expect(refused, 4, "approve without presence")
    finally:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(held)
    still = j.shim({"command": "make deploy"})
    assert still["decision"] == "deny"
    assert approval_id in still["reason"]  # still pending, the same approval

    # 7. Kill, then every call is denied; measure how fast.
    kill_started = time.perf_counter()
    kill = j.cli("run", "kill")
    kill_returned = time.perf_counter()
    _expect(kill, 0, "run kill")
    after = [j.shim({"command": f"echo call {index}"}) for index in range(CALLS_AFTER_KILL)]
    assert all(a["decision"] == "deny" for a in after), after
    # The first call is made right after the kill command returns.
    kill_to_first_deny = (kill_returned - kill_started) + after[0]["seconds"]
    worst = max(a["seconds"] for a in after)
    assert after[0]["seconds"] < KILL_TARGET_S, after[0]
    assert worst < POLICY_TIMEOUT_S, f"slowest denied call took {worst:.3f} s"
    resume = j.cli("run", "resume", run_id)
    _expect(resume, 5, "resume after kill")

    # 8. Verify passes while the daemon runs and after it stops; tampering is caught.
    code, report = j.verify()
    assert code in (0, 6), report
    assert {f["code"] for f in report.get("findings", [])} <= {"unsigned_tail"}, report
    stop_daemon(world)
    code, report = j.verify()
    assert (code, report["status"]) == (0, "pass"), report
    records = world.kk_home / "recorder" / "records.jsonl"
    text = records.read_text()
    # Records are content-free: hashes and names, never the command text.
    assert "make deploy" not in text
    assert "krewkal resume" not in text
    lines = text.splitlines()
    allowed = '"krewkal.decision.outcome":"proceed"'
    index = next(i for i, line in enumerate(lines) if allowed in line)
    lines[index] = lines[index].replace(allowed, '"krewkal.decision.outcome":"deny"')
    records.write_text("\n".join(lines) + "\n")
    code, report = j.verify()
    assert code == 1, report
    assert "hash_mismatch" in {f["code"] for f in report["findings"]}, report
    return {
        "kill_command_s": round(kill_returned - kill_started, 3),
        "kill_to_first_deny_s": round(kill_to_first_deny, 3),
        "first_denied_call_s": round(after[0]["seconds"], 3),
        "denied_call_max_s": round(worst, 3),
        "denied_call_mean_s": round(sum(a["seconds"] for a in after) / len(after), 3),
        "calls_after_kill": len(after),
    }
