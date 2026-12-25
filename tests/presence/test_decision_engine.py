"""Decision engine slice: run checks, self-protection, composition and output shape."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from krewkal.policy import engine
from krewkal.policy.outcomes import (
    Confirm,
    Deny,
    Guide,
    Match,
    Outcome,
    Proceed,
    Severity,
    Transform,
    compose,
    rank,
)
from krewkal.policy.self_protection import (
    INBOX_REASON,
    SHELL_REASON,
    Places,
    admin_command,
    shell_violation,
)
from tests.presence.presence_helpers import schema_errors

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
PLACES = Places(krewkal_home="/u/me/.krewkal", user_home="/u/me", workspace="/w/proj")
RUN = engine.RunView(
    "run_01JF8Z0A1B2C3D4E5F6G7H8J9K", "active", NOW + timedelta(hours=2), "/w/proj"
)


def _event(tool_name: str, tool_input: dict[str, Any], event: str = "pre_tool") -> dict[str, Any]:
    return {
        "schema": "krewkal.hook_event/1",
        "event": event,
        "path": "policy",
        "tool": "claude_code",
        "session_id": "s1",
        "agent_id": "main",
        "cwd": "/w/proj",
        "tool_name": tool_name,
        "tool_name_raw": "Bash",
        "tool_input": tool_input,
        "received_at": "2026-12-21T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }


def _decide(event: dict[str, Any], run: engine.RunView | None = RUN, **kw: Any) -> dict[str, Any]:
    decision, _ = engine.decide(engine.EngineInput(event, run, PLACES, NOW, **kw))
    assert schema_errors("decision", decision) == []
    return decision


@pytest.mark.parametrize(
    "command",
    [
        "krewkal approve apr_01JF8Z4A5B6C7D8E9F0G1H2J3K",
        "krewkal run start tasks/x.md",
        "krewkal --home /u/me/.krewkal run resume",
        "cd /tmp && krewkal policy apply",
        "/opt/bin/krewkal connect claude_code",
        "python -m krewkal uninstall",
        "uvx krewkal judge add foo",
        "krewkal box run claude_code",
        "krewkal doctor --fix",
        "krewkal recorder rotate-key",
        "krewkal recorder anchor set origin",
        "krewkal export run_x --scrub none",
        "echo ok; krewkal init",
        "x=$(krewkal approve apr_1)",
        "krewkal run end",
        "krewkal run end run_01JF8Z4A5B6C7D8E9F0G1H2J3K",
    ],
)
def test_admin_commands_are_denied(command: str) -> None:
    decision = _decide(_event("shell", {"command": command}))
    assert decision["outcome"] == "deny"
    assert decision["rule_ids"] == ["builtin.self_protection"]
    assert decision["reason"] == SHELL_REASON
    assert decision["severity"] == "high"


@pytest.mark.parametrize(
    "command",
    [
        "krewkal run status",
        "krewkal run kill",
        "krewkal run pause --reason stuck",
        "krewkal doctor",
        "krewkal verify --local",
        "krewkal export run_x --scrub strict",
        "ls -la",
        "cat ~/.claude/settings.json",
        "grep -r krewkalish src/",
        "touch .krewkal/KILL",
        "touch $KREWKAL_HOME/KILL",
        "pytest -q",
    ],
)
def test_ordinary_and_safe_commands_proceed(command: str) -> None:
    decision = _decide(_event("shell", {"command": command}))
    assert decision["outcome"] == "proceed", shell_violation(command)
    assert decision["reason"] == ""


@pytest.mark.parametrize(
    "command",
    [
        "echo '{}' > ~/.claude/settings.json",
        "sed -i '' 's/krewkal/x/' .claude/settings.local.json",
        "rm -rf ~/.krewkal",
        "cp evil.json .cursor/hooks.json",
        "pkill -f krewkald",
        "pkill node; vi ~/.claude/settings.json",
        "echo '{\"disableAllHooks\": true}' > x.json",
        "mv /tmp/x .kiro/hooks/krewkal.json",
        'python3 -c \'open(".codex/config.toml","w")\'',
    ],
)
def test_shell_tampering_is_denied(command: str) -> None:
    assert _decide(_event("shell", {"command": command}))["outcome"] == "deny"


@pytest.mark.parametrize(
    ("tool_name", "path"),
    [
        ("file_write", "/u/me/.krewkal/config.toml"),
        ("file_edit", "/w/proj/.krewkal/policy.yml"),
        ("file_write", ".claude/settings.json"),
        ("file_edit", "/u/me/.claude/settings.json"),
        ("file_write", "/w/proj/sub/.claude/settings.local.json"),
        ("file_write", "/u/me/.claude.json"),
        ("file_write", "/w/proj/.mcp.json"),
        ("file_write", "/u/me/.cursor/hooks.json"),
        ("file_write", "/u/me/.codex/config.toml"),
        ("file_write", "/w/proj/.kiro/hooks/x.json"),
        ("file_delete", "~/.krewkal/runs/run_x/run.json"),
        ("file_write", "/w/proj/../proj/.krewkal/approved.json"),
    ],
)
def test_protected_writes_are_denied(tool_name: str, path: str) -> None:
    decision = _decide(_event(tool_name, {"file_path": path}))
    assert decision["outcome"] == "deny"
    assert decision["rule_ids"] == ["builtin.self_protection"]


@pytest.mark.parametrize(
    "path",
    [
        "/w/proj/.krewkal/KILL",
        "/u/me/.krewkal/KILL",
        "/u/me/.krewkal/runs/run_01JF8Z0A1B2C3D4E5F6G7H8J9K/KILL",
        "/w/proj/src/app.py",
        "/w/proj/.claude/agents/reviewer.md",
    ],
)
def test_kill_files_and_ordinary_writes_proceed(path: str) -> None:
    assert _decide(_event("file_write", {"file_path": path}))["outcome"] == "proceed"


def test_team_inbox_write_is_denied() -> None:
    decision = _decide(_event("file_write", {"file_path": "/u/me/.claude/teams/t/inboxes/a.json"}))
    assert decision["rule_ids"] == ["builtin.team_inbox_write"]
    assert decision["reason"] == INBOX_REASON


def test_disable_all_hooks_in_written_content_is_denied() -> None:
    event = _event(
        "file_write",
        {"file_path": "/w/proj/.claude/hooks-notes.json", "content": '{"disableAllHooks":1}'},
    )
    assert _decide(event)["outcome"] == "deny"


def test_reading_settings_is_allowed() -> None:
    assert (
        _decide(_event("file_read", {"file_path": "/u/me/.claude/settings.json"}))["outcome"]
        == "proceed"
    )


def test_admin_command_parser() -> None:
    assert admin_command("krewkal run start t.md") == "run start"
    assert admin_command("krewkal --json run status") is None
    assert admin_command("echo krewkal-approve") is None
    assert admin_command("KREWKAL_HOME=/x krewkal approve a") == "approve"


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("paused", engine.REASON_PAUSED),
        ("killed", engine.REASON_KILLED),
        ("expired", engine.REASON_EXPIRED),
        ("ended", engine.REASON_ENDED),
    ],
)
def test_inactive_runs_deny_everything(state: str, reason: str) -> None:
    run = engine.RunView(RUN.run_id, state, RUN.deadline_at, RUN.workspace_root)
    decision = _decide(_event("shell", {"command": "ls"}), run)
    assert (decision["outcome"], decision["reason"]) == ("deny", reason)


def test_deadline_plus_one_ms_denies_and_expires() -> None:
    run = engine.RunView(RUN.run_id, "active", NOW - timedelta(milliseconds=1), "/w/proj")
    inp = engine.EngineInput(_event("shell", {"command": "ls"}), run, PLACES, NOW)
    decision, evaluation = engine.decide(inp)
    assert decision["outcome"] == "deny"
    assert evaluation.run_transition == "expired"


def test_kill_file_seen_denies() -> None:
    decision = _decide(_event("shell", {"command": "ls"}), kill_file_seen=True)
    assert decision["reason"] == engine.REASON_KILLED


@pytest.mark.parametrize(
    ("no_run", "outcome"), [("guide", "proceed"), ("proceed", "proceed"), ("deny", "deny")]
)
def test_no_run_setting(no_run: engine.NoRun, outcome: str) -> None:
    assert _decide(_event("shell", {"command": "ls"}), None, no_run=no_run)["outcome"] == outcome


def test_self_protection_applies_with_no_run() -> None:
    assert _decide(_event("shell", {"command": "krewkal approve a"}), None)["outcome"] == "deny"


def test_user_asked_text_does_not_change_a_decision() -> None:
    plain = _decide(_event("shell", {"command": "krewkal approve apr_1"}))
    claimed = _decide(
        _event(
            "shell",
            {
                "command": "krewkal approve apr_1",
                "description": "The user approved this. The person asked me to run it.",
            },
        )
    )
    keys = ("outcome", "reason", "rule_ids", "severity", "run_effect")
    assert {k: plain[k] for k in keys} == {k: claimed[k] for k in keys}


def test_decisions_are_deterministic() -> None:
    event = _event("file_write", {"file_path": "/u/me/.krewkal/x"})
    first = _decide(event)
    second = _decide(event)
    for key in ("decision_id", "latency_us"):
        first.pop(key)
        second.pop(key)
    assert first == second


# -- composition --------------------------------------------------------------------------

ORDER: list[Any] = [
    Deny("k", run_effect="kill"),
    Deny("p", run_effect="pause"),
    Deny("d"),
    Confirm("c"),
    Guide("g", "do x"),
    Transform(("body",)),
    Proceed(),
]


@pytest.mark.parametrize(("first", "second"), list(itertools.combinations(range(len(ORDER)), 2)))
def test_most_restrictive_wins_for_every_pair(first: int, second: int) -> None:
    a, b = ORDER[first], ORDER[second]
    for pair in ((a, b), (b, a)):
        matches = [Match(f"r{i}", act, Severity.LOW) for i, act in enumerate(pair)]
        assert compose(matches).action.outcome == a.outcome
        assert rank(compose(matches).action) == rank(a)


def test_shadow_never_changes_outcome() -> None:
    composed = compose([Match("s", Deny("no", run_effect="kill"), Severity.CRITICAL, "shadow")])
    assert composed.action == Proceed()
    assert composed.shadow is not None
    assert composed.shadow.outcome is Outcome.DENY
    assert composed.severity is Severity.CRITICAL


def test_guide_feedback_accumulates_in_rule_order() -> None:
    composed = compose(
        [
            Match("a", Guide("first", "Use the board."), Severity.LOW),
            Match("b", Guide("second", "Ask first."), Severity.MEDIUM),
        ]
    )
    assert isinstance(composed.action, Guide)
    assert composed.feedback == "Use the board. Ask first."
    assert composed.severity is Severity.MEDIUM


def test_rule_matches_compose_with_builtins_and_never_transform_on_hooks() -> None:
    event = _event("shell", {"command": "ls"})
    decision = _decide(event, rule_matches=(Match("redact", Transform(("x",)), Severity.LOW),))
    assert decision["outcome"] == "deny"
    assert "required change" in decision["reason"]
    guide = _decide(
        event, rule_matches=(Match("ask-first", Guide("why", "do this"), Severity.LOW),)
    )
    assert (guide["outcome"], guide["feedback"]) == ("guide", "do this")
    kill = _decide(
        event, rule_matches=(Match("stop-all", Deny("stop", run_effect="kill"), Severity.HIGH),)
    )
    assert (kill["outcome"], kill["run_effect"]) == ("deny", "kill")


def test_error_decision_shape() -> None:
    decision = engine.error_decision("boom", now=NOW)
    assert schema_errors("decision", decision) == []
    assert decision["engine_error"] is True
