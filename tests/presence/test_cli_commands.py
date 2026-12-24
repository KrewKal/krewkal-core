"""The CLI commands built in this slice, run as a subprocess against a live daemon."""

from __future__ import annotations

import json

import pytest

from tests.core.core_helpers import MemorySecrets
from tests.presence.presence_helpers import Env, make_daemon, run_cli, serving, write_task

COMMANDS_WITH_HELP = [
    ["run", "start"],
    ["run", "status"],
    ["run", "pause"],
    ["run", "kill"],
    ["run", "resume"],
    ["run", "end"],
    ["approve"],
    ["verify"],
    ["doctor"],
]


@pytest.mark.parametrize("command", COMMANDS_WITH_HELP, ids=" ".join)
def test_help_for_every_command(env: Env, command: list[str]) -> None:
    proc = run_cli(env, [*command, "--help"])
    assert proc.returncode == 0
    assert "usage: krewkal" in proc.stdout
    assert proc.stdout.isascii()


def test_usage_error_exit_two(env: Env) -> None:
    assert run_cli(env, ["run"]).returncode == 2
    assert run_cli(env, ["approve"]).returncode == 2
    assert run_cli(env, ["bogus"]).returncode == 2


def initialise(env: Env) -> MemorySecrets:
    """Start and stop the daemon once, as ``init`` would, so the home has its store.

    Returns the secrets, so a later daemon on the same home can open that store.
    """
    secrets = MemorySecrets()
    with serving(make_daemon(env, secrets=secrets)):
        pass
    return secrets


def test_daemon_down_exit_three_and_json_error(env: Env) -> None:
    # Before the first daemon start the home is not initialised: exit 7 and the hint.
    fresh = run_cli(env, ["--json", "run", "status"])
    assert fresh.returncode == 7
    assert json.loads(fresh.stdout)["error"]["code"] == "not_initialised"
    initialise(env)
    proc = run_cli(env, ["run", "status"])
    assert proc.returncode == 3
    assert "not reachable" in proc.stderr
    proc = run_cli(env, ["--json", "run", "resume"])
    assert proc.returncode == 3
    assert json.loads(proc.stdout)["error"]["code"] == "daemon_unreachable"
    assert run_cli(env, ["approve", "apr_01JF8Z4A5B6C7D8E9F0G1H2J3K"]).returncode == 3


def test_kill_with_daemon_down_writes_kill_file(env: Env) -> None:
    proc = run_cli(env, ["run", "kill"])
    assert proc.returncode == 0
    assert "not reachable" in proc.stdout
    assert (env.workspace / ".krewkal" / "KILL").exists()
    proc = run_cli(env, ["run", "kill", "--all"])
    assert proc.returncode == 0
    assert env.kk_home.kill_file.exists()


def test_lifecycle_exit_codes(env: Env) -> None:
    task = write_task(env)
    with serving(make_daemon(env), env.workspace):
        start = run_cli(env, ["run", "start", task])
        assert start.returncode == 0, start.stderr
        assert "Started run_" in start.stdout
        assert "Waiting for your approval" in start.stderr
        assert run_cli(env, ["run", "start", task]).returncode == 5
        status = run_cli(env, ["--json", "run", "status"])
        run = json.loads(status.stdout)
        assert run["state"] == "active"
        assert run_cli(env, ["run", "pause", "--reason", "lunch"]).returncode == 0
        # Pausing a paused run changes nothing (run.md has no paused-to-paused row).
        again = run_cli(env, ["--json", "run", "pause"])
        assert again.returncode == 0
        assert json.loads(again.stdout)["state_reason"] == "person_pause"
        resume = run_cli(env, ["run", "resume", run["run_id"]])
        assert resume.returncode == 0, resume.stderr
        assert "Resumed" in resume.stdout
        kill = run_cli(env, ["run", "kill"])
        assert kill.returncode == 0
        assert "Killed" in kill.stdout
        assert env.kk_home.run_kill_file(run["run_id"]).exists()
        assert run_cli(env, ["run", "resume"]).returncode == 5
        assert run_cli(env, ["run", "end"]).returncode == 5


def test_presence_commands_exit_four_without_mechanism(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = write_task(env)
    with serving(make_daemon(env), env.workspace):
        assert run_cli(env, ["run", "start", task]).returncode == 0
        assert run_cli(env, ["run", "pause"]).returncode == 0
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "unavailable")
        proc = run_cli(env, ["--json", "run", "resume"])
        assert proc.returncode == 4
        assert json.loads(proc.stdout)["error"]["code"] == "presence_required"
        assert run_cli(env, ["doctor", "--fix"]).returncode == 4
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "cancelled")
        assert run_cli(env, ["run", "resume"]).returncode == 4
        status = json.loads(run_cli(env, ["--json", "run", "status"]).stdout)
        assert status["state"] == "paused"


def test_approve_unknown_and_verify_without_chain(env: Env) -> None:
    with serving(make_daemon(env), env.workspace):
        assert run_cli(env, ["approve", "apr_01JF8Z4A5B6C7D8E9F0G1H2J3K"]).returncode == 1
        # verify is offline: with no chain or no bundle file it is a usage error (exit 2).
        no_chain = run_cli(env, ["verify", "--local"])
        assert no_chain.returncode == 2
        assert "no recorder chain" in no_chain.stderr
        assert run_cli(env, ["verify", "bundle.zip"]).returncode == 2
        fix = run_cli(env, ["--json", "doctor", "--fix"])
        assert fix.returncode == 0
        assert json.loads(fix.stdout) == {"repaired": [], "errors": []}


def test_doctor(env: Env) -> None:
    fresh = run_cli(env, ["doctor"], KREWKAL_TEST_PRESENCE="ok")
    assert fresh.returncode == 7
    assert fresh.stdout == "not initialised: run 'krewkal init'\n"
    secrets = initialise(env)
    down = run_cli(env, ["--json", "doctor"], KREWKAL_TEST_PRESENCE="ok")
    assert down.returncode == 1
    checks = {c["check"]: c for c in json.loads(down.stdout)["checks"]}
    assert checks["home"]["status"] == "ok"
    assert checks["admin socket"]["status"] == "fail"
    assert checks["presence"]["status"] == "warn"
    with serving(make_daemon(env, secrets=secrets), env.workspace):
        up = run_cli(env, ["doctor"], KREWKAL_TEST_PRESENCE="ok")
        assert up.returncode == 0, up.stdout
        assert "test mode" in up.stdout


def test_doctor_reports_missing_mechanism(env: Env) -> None:
    initialise(env)
    proc = run_cli(env, ["--json", "doctor"], KREWKAL_TEST_PRESENCE="")
    checks = {c["check"]: c for c in json.loads(proc.stdout)["checks"]}
    assert checks["presence"]["status"] in ("ok", "fail")
    assert "test mode" not in checks["presence"]["detail"]


def test_hook_subcommand_runs_the_shim(env: Env) -> None:
    proc = run_cli(
        env,
        [
            "hook",
            "claude_code",
            "SessionStart",
            "--home",
            str(env.kk_home.root),
            "--path",
            "context",
        ],
        stdin="{}",
    )
    assert (proc.returncode, proc.stdout) == (0, "")


def test_in_process_commands(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from krewkal.cli.commands import run_cli as cli

    monkeypatch.chdir(env.workspace)
    task = write_task(env)
    out, err = io.StringIO(), io.StringIO()
    assert cli(["run", "status"], out, err) == 7  # not initialised yet
    with serving(make_daemon(env), env.workspace):
        assert cli(["--quiet", "run", "start", task], out, err) == 0
        assert cli(["run", "status"], out, err) == 0
        assert cli(["--json", "run", "pause"], out, err) == 0
        assert cli(["run", "resume"], out, err) == 0
        assert cli(["run", "end"], out, err) == 0
        assert cli(["run", "end"], out, err) == 5  # the run here has already ended
        assert cli(["doctor"], out, err) == 0
        assert cli(["doctor", "--fix"], out, err) == 0
        assert cli(["approve", "apr_01JF8Z4A5B6C7D8E9F0G1H2J3K"], out, err) == 1
        assert cli(["verify", "--local"], out, err) == 2  # no chain in this home
    assert "Started run_" not in out.getvalue()
    assert '"state": "paused"' in out.getvalue()
    assert cli(["run", "kill", "--all"], out, err) == 0
    assert cli([], out, err) == 0


def test_daemon_process_starts_serves_and_stops(env: Env) -> None:
    import signal
    import subprocess
    import sys
    import time

    from krewkal.core import rpc

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "krewkal.core.daemon",
            "--home",
            str(env.kk_home.root),
            "--insecure-file-keys",
        ],
        env=env.environ(KREWKAL_TEST_PRESENCE="ok"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 20
        while not env.kk_home.admin_socket.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        health = rpc.call(
            str(env.kk_home.admin_socket), "daemon.health", {"client": {"kind": "cli"}}
        )
        assert health["status"] == "ok"
        assert env.kk_home.pid_file.read_text().strip() == str(proc.pid)
        task = write_task(env)
        init = run_cli(env, ["init", "--no-service", "--no-connect"])
        assert init.returncode == 0  # applies the policy
        assert "'krewkal lookback' shows what your agents did" in init.stdout
        assert run_cli(env, ["run", "start", task]).returncode == 0
    finally:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=20)
    assert proc.returncode == 0
    assert not env.kk_home.admin_socket.exists()
    assert not env.kk_home.decision_socket.exists()


def test_ending_an_active_run_needs_presence(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    # ADR 0028: without presence, ending an active run is refused and the run stays active.
    task = write_task(env)
    with serving(make_daemon(env), env.workspace):
        assert run_cli(env, ["run", "start", task]).returncode == 0
        for result in ("unavailable", "cancelled"):
            monkeypatch.setenv("KREWKAL_TEST_PRESENCE", result)
            assert run_cli(env, ["run", "end"]).returncode == 4
            status = json.loads(run_cli(env, ["--json", "run", "status"]).stdout)
            assert status["state"] == "active"
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
        end = run_cli(env, ["run", "end"])
        assert end.returncode == 0, end.stderr
        assert "Ended" in end.stdout


def test_init_hardened_writes_the_hardened_policy(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from krewkal.policy.policy_file import (
        POLICY_REL_PATH,
        hardened_policy,
        parse_policy,
    )

    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
    with serving(make_daemon(env)):
        proc = run_cli(env, ["--json", "init", "--hardened", "--no-service", "--no-connect"])
        assert proc.returncode == 0, proc.stderr
        value = json.loads(proc.stdout)
        assert value["policy_written"] is True
        assert value["policy_kind"] == "hardened"
        written = (env.workspace / POLICY_REL_PATH).read_text(encoding="utf-8")
        assert written == hardened_policy()
        doc = parse_policy(written.encode("utf-8")).doc
        assert doc["no_run"] == "deny"
        for builtin in ("builtin.scope", "builtin.egress_default"):
            assert doc["builtin_modes"][builtin] == "enforce"
        training = next(r for r in doc["rules"] if r["id"] == "no-training-jobs")
        assert training["mode"] == "enforce"
        # A second --hardened does not overwrite the policy that is there now.
        again = run_cli(env, ["init", "--hardened", "--no-service", "--no-connect"])
        assert again.returncode == 2
        assert "already exists" in again.stderr


def test_init_default_stays_shadow_first(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    from krewkal.policy.policy_file import POLICY_REL_PATH, STARTER_POLICY

    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
    with serving(make_daemon(env)):
        proc = run_cli(env, ["--json", "init", "--no-service", "--no-connect"])
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["policy_kind"] == "starter"
        assert (env.workspace / POLICY_REL_PATH).read_text(encoding="utf-8") == STARTER_POLICY
