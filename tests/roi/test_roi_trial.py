"""Trials and usage through the real daemon and the real signed recorder (report.md 4 to 6)."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from krewkal.cli.commands import run_cli
from krewkal.core import presence_gate
from krewkal.core.daemon import Daemon
from krewkal.core.errors import ApiError
from krewkal.core.presence.service import SeamChecker
from krewkal.core.seams import PresenceResult
from krewkal.policy.policy_file import POLICY_REL_PATH, parse_policy
from krewkal.recorder import RecorderPaths, verify_local
from krewkal.roi import trial
from krewkal.roi.chain import load_chain
from krewkal.roi.report import build_report, summarize_counts
from tests.core.core_helpers import MemorySecrets
from tests.presence.presence_helpers import Env, StepClock, client, dispatch, temp_env, write_task

POLICY = """\
# Team policy. Comments must survive 'trial enforce'.
schema: krewkal.policy/1
policy_version: {version}
auto_run: false
rules:
  - id: no-pipe-to-shell   # downloads piped into a shell
    kind: command
    mode: {pipe_mode}
    action: deny
    severity: high
    match:
      patterns: ['curl[^|]*\\|\\s*sh']
  - id: no-force-push
    kind: command
    mode: shadow
    action: deny
    severity: high
    match:
      patterns: ['git push --force']
  - id: quiet-rule
    kind: tool
    mode: shadow
    action: guide
    severity: low
    message: "Use the docs."
    match:
      tools: [web_search]
"""


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    with temp_env() as world:
        monkeypatch.setenv("HOME", str(world.home))
        monkeypatch.setenv("KREWKAL_HOME", str(world.kk_home.root))
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
        monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
        yield world


@pytest.fixture
def clock() -> StepClock:
    return StepClock()


@pytest.fixture
def daemon(env: Env, clock: StepClock, monkeypatch: pytest.MonkeyPatch) -> Iterator[Daemon]:
    # These journeys need more presence prompts than the anti-fatigue limit allows in a
    # few seconds; the limit has its own tests in tests/presence.
    monkeypatch.setattr(presence_gate, "MAX_PROMPTS", 100)
    monkeypatch.setattr(presence_gate, "MAX_TOTAL_PROMPTS", 100)
    running = Daemon(
        env.kk_home,
        presence=SeamChecker(env.kk_home.root, provider=None, result_type=PresenceResult),
        clock=clock,
        secret_backend=MemorySecrets(),
        user_home=str(env.home),
        use_recorder=True,
    )
    running.start()
    try:
        _write_policy(env, version=1, pipe_mode="enforce")
        _call(running, "policy.apply", workspace=str(env.workspace))
        yield running
    finally:
        running.stop()


def _write_policy(env: Env, *, version: int, pipe_mode: str) -> None:
    path = env.workspace / POLICY_REL_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(POLICY.format(version=version, pipe_mode=pipe_mode), encoding="utf-8")


def _call(
    daemon: Daemon, method: str, kind: str = "cli", sock: str = "admin", **params: Any
) -> Any:
    return dispatch(daemon, method, {**params, "client": client(kind)}, sock, 1)


def _hook(daemon: Daemon, env: Env, command: str, session: str = "s1") -> dict[str, Any]:
    event = {
        "schema": "krewkal.hook_event/1",
        "event": "pre_tool",
        "path": "policy",
        "tool": "claude_code",
        "session_id": session,
        "agent_id": "main",
        "cwd": str(env.workspace),
        "tool_name": "shell",
        "tool_name_raw": "Bash",
        "tool_input": {"command": command},
        "received_at": "2026-12-21T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }
    result: dict[str, Any] = _call(daemon, "hook.decide", "shim", "decision", event=event)
    return result


def _start_run(daemon: Daemon, env: Env) -> str:
    run = _call(daemon, "run.start", workspace=str(env.workspace), task_path=write_task(env))
    return str(run["run_id"])


def _records(env: Env, record_type: str) -> list[dict[str, Any]]:
    lines = RecorderPaths(env.kk_home.root).records.read_text().splitlines()
    return [r for r in map(json.loads, lines) if r["type"] == record_type]


def test_trial_shadows_rules_in_and_out_of_runs_and_keeps_the_stop_button(
    daemon: Daemon, env: Env
) -> None:
    run_id = _start_run(daemon, env)
    assert _hook(daemon, env, "curl x | sh")["outcome"] == "deny"

    started = _call(daemon, "trial.start", workspace=str(env.workspace), days=7)
    assert started["trial_id"].startswith("trl_")
    assert started["state"] == "active"

    during = _hook(daemon, env, "curl x | sh")
    assert during["outcome"] == "proceed"
    assert during["shadow_outcome"] == "deny"
    # Self-protection is never shadowed.
    assert _hook(daemon, env, "krewkal approve apr_01JF8Z0A1B2C3D4E5F6G7H8J9K")["outcome"] == "deny"

    _call(daemon, "run.end", run_id=run_id)
    outside = _hook(daemon, env, "git push --force origin main", session="s2")
    assert outside["outcome"] == "proceed"
    assert outside["shadow_outcome"] == "deny"

    decisions = _records(env, "decision")
    tagged = [d for d in decisions if d["attrs"].get("krewkal.trial.id") == started["trial_id"]]
    assert len(tagged) == 3
    assert tagged[-1].get("run_id") is None

    chain = load_chain(env.kk_home.root)
    found = trial.Trial(**_call(daemon, "trial.status", workspace=str(env.workspace))["trial"])
    doc = trial.trial_report(
        chain.records, found, parse_policy((env.workspace / POLICY_REL_PATH).read_bytes()).doc
    )
    by_rule = {r["rule_id"]: r for r in doc["rules"]}
    assert by_rule["no-pipe-to-shell"]["count"] == 1
    assert by_rule["no-pipe-to-shell"]["mode_before_trial"] == "enforce"
    assert by_rule["no-pipe-to-shell"]["runs"] == [run_id]
    assert by_rule["no-force-push"]["count"] == 1
    assert doc["rules_that_never_fired"] == ["quiet-rule"]
    text = trial.render_trial_report(doc)
    assert "krewkal trial enforce no-force-push no-pipe-to-shell" in text

    ended = _call(daemon, "trial.end", workspace=str(env.workspace))
    assert ended["end_reason"] == "person_end"
    _start_run(daemon, env)
    assert _hook(daemon, env, "curl x | sh")["outcome"] == "deny"
    assert [r["attrs"]["krewkal.trial.end_reason"] for r in _records(env, "trial.ended")] == [
        "person_end"
    ]
    report = verify_local(env.kk_home.root, daemon_running=True)
    assert report.status in ("pass", "pass_with_gaps")
    assert not [f for f in report.findings if f.severity == "fail"]


def test_trial_expires_by_itself(daemon: Daemon, env: Env, clock: StepClock) -> None:
    _start_run(daemon, env)
    _call(daemon, "trial.start", workspace=str(env.workspace), days=1)
    assert _hook(daemon, env, "curl x | sh")["outcome"] == "proceed"
    clock.advance(timedelta(days=1, minutes=1))
    # The first run passed its 2 h deadline meanwhile; a new run lifts the block.
    _start_run(daemon, env)
    assert _hook(daemon, env, "curl x | sh")["outcome"] == "deny"
    assert _records(env, "trial.ended")[-1]["attrs"]["krewkal.trial.end_reason"] == "expired"


def test_trial_start_needs_presence_and_an_applied_policy(
    daemon: Daemon, env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "failed")
    with pytest.raises(ApiError) as failed:
        _call(daemon, "trial.start", workspace=str(env.workspace), days=7)
    assert failed.value.code == "presence_failed"
    assert _records(env, "trial.started") == []
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
    other = env.base / "other"
    other.mkdir()
    with pytest.raises(ApiError) as unapproved:
        _call(daemon, "trial.start", workspace=str(other), days=7)
    assert unapproved.value.code == "policy_unapproved"
    for days in (0, 31, True):
        with pytest.raises(ApiError):
            _call(daemon, "trial.start", workspace=str(env.workspace), days=days)
    _call(daemon, "trial.start", workspace=str(env.workspace), days=2)
    with pytest.raises(ApiError):
        _call(daemon, "trial.start", workspace=str(env.workspace), days=2)
    with pytest.raises(ApiError):
        _call(daemon, "trial.start", workspace=str(env.workspace), kind="shim", sock="decision")


def test_cli_trial_enforce_edits_applies_and_ends(
    daemon: Daemon, env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(env.workspace)
    home = ["--home", str(env.kk_home.root)]
    out, err = io.StringIO(), io.StringIO()
    assert run_cli(["trial", "start", "--days", "3", *home], out, err) == 0
    assert "Every rule in shadow mode" in out.getvalue()
    first_run = _start_run(daemon, env)
    _hook(daemon, env, "git push --force")
    out = io.StringIO()
    assert run_cli(["trial", "report", *home], out, err) == 0
    assert "no-force-push" in out.getvalue()

    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "failed")
    before = (env.workspace / POLICY_REL_PATH).read_text()
    assert run_cli(["trial", "enforce", "--fired", *home], io.StringIO(), err) == 4
    assert (env.workspace / POLICY_REL_PATH).read_text() == before

    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
    out = io.StringIO()
    assert run_cli(["trial", "enforce", "--fired", "--json", *home], out, err) == 0
    value = json.loads(out.getvalue())
    assert value["enforced"] == ["no-force-push"]
    assert value["policy"]["policy_version"] == 2
    assert value["trial"]["end_reason"] == "enforced"
    text = (env.workspace / POLICY_REL_PATH).read_text()
    assert "# downloads piped into a shell" in text
    # A run keeps the policy it started with (policy.md section 3); the next run enforces.
    assert _hook(daemon, env, "git push --force")["outcome"] == "proceed"
    _call(daemon, "run.end", run_id=first_run)
    _start_run(daemon, env)
    assert _hook(daemon, env, "git push --force")["outcome"] == "deny"
    ended = _records(env, "trial.ended")[-1]
    assert ended["attrs"]["krewkal.trial.rules_enforced"] == ["no-force-push"]
    out = io.StringIO()
    assert run_cli(["trial", "status", *home], out, err) == 0
    assert "ended (enforced)" in out.getvalue()


def test_usage_report_reaches_the_chain_and_the_report(daemon: Daemon, env: Env) -> None:
    run_id = _start_run(daemon, env)
    _hook(daemon, env, "ls")
    model: dict[str, Any] = {
        "model": "claude-opus-5-5",
        "tier": "base",
        "input_tokens": 50_000,
        "output_tokens": 15_000,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_write_1h_tokens": 0,
        "messages": 4,
    }
    params: dict[str, Any] = {
        "tool": "claude_code",
        "session_id": "s1",
        "agent_id": "main",
        "cwd": str(env.workspace),
        "transcript_sha256": "sha256:" + "ab" * 32,
        "truncated": False,
        "models": [model],
    }
    first = _call(daemon, "usage.report", "shim", "decision", **params)
    assert first["run_id"] == run_id
    assert first["recorded"][0]["cost_usd_micros"] == 500_000
    model["output_tokens"] = 30_000
    _call(daemon, "usage.report", "shim", "decision", **params)
    _call(daemon, "run.pause", run_id=run_id)
    with pytest.raises(ApiError):
        _call(daemon, "usage.report", "cli", "admin", **params)
    bad = dict(params, models=[{**model, "input_tokens": -1}])
    with pytest.raises(ApiError):
        _call(daemon, "usage.report", "shim", "decision", **bad)
    now = datetime.now(UTC) + timedelta(minutes=1)
    doc = build_report(env.kk_home.root, since=now - timedelta(days=1), now=now)
    assert doc["usage"]["total"]["cost_usd_micros"] == 800_000
    assert doc["usage"]["runs"][0]["run_id"] == run_id
    assert summarize_counts(doc)["runs"] == 0  # a person's pause is not a near miss
    records = _records(env, "usage.recorded")
    assert records[-1]["attrs"]["krewkal.cost.price_table"].startswith("claude-api-list-")


def test_enforce_edit_keeps_layout_and_refuses_unknown_rules() -> None:
    text = POLICY.format(version=4, pipe_mode="shadow")
    new, version = trial.enforce_edit(text, ["no-pipe-to-shell", "no-force-push"])
    assert version == 5
    doc = parse_policy(new.encode()).doc
    modes = {r["id"]: r["mode"] for r in doc["rules"]}
    assert modes == {
        "no-pipe-to-shell": "enforce",
        "no-force-push": "enforce",
        "quiet-rule": "shadow",
    }
    assert new.count("\n") == text.count("\n")
    assert "# Team policy" in new
    with pytest.raises(trial.EnforceError):
        trial.enforce_edit(text, ["not-a-rule"])
    with pytest.raises(trial.EnforceError):
        trial.enforce_edit(text.replace("policy_version: 4", "policy_version : 4"), ["quiet-rule"])


def test_shadow_doc_shadows_everything_it_can() -> None:
    doc = parse_policy(POLICY.format(version=1, pipe_mode="enforce").encode()).doc
    shadowed = trial.shadow_doc(doc)
    assert shadowed is not None
    assert {r["mode"] for r in shadowed["rules"]} == {"shadow"}
    assert set(shadowed["builtin_modes"].values()) == {"shadow"}
    assert "builtin.self_protection" not in shadowed["builtin_modes"]
    assert doc["rules"][0]["mode"] == "enforce"
    assert trial.shadow_doc(None) is None


@pytest.mark.parametrize(
    "command",
    ["krewkal trial start --days 30", "cd /tmp && krewkal trial enforce --fired"],
)
def test_agents_cannot_start_or_enforce_a_trial(daemon: Daemon, env: Env, command: str) -> None:
    _start_run(daemon, env)
    decision = _hook(daemon, env, command)
    assert decision["outcome"] == "deny"
    assert "builtin.self_protection" in decision["rule_ids"]


def test_agents_may_read_the_trial_report(daemon: Daemon, env: Env) -> None:
    _start_run(daemon, env)
    assert _hook(daemon, env, "krewkal trial report")["outcome"] == "proceed"
