"""Policy files (policy.md sections 2 to 4): parsing, schema, hashing, pattern checks, and
command and tool rules turned into engine matches."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from krewkal.board.run_limits import BUILTIN_MAX_DEADLINE, resolve_limits
from krewkal.core.ids import duration_minutes
from krewkal.policy.outcomes import Confirm, Deny, Guide, Proceed, Severity
from krewkal.policy.policy_file import (
    POLICY_REL_PATH,
    STARTER_POLICY,
    PolicyError,
    hardened_policy,
    parse_policy,
    read_policy,
    rule_summary,
)
from krewkal.policy.rules import alert_rule_ids, evaluate_rules, unevaluated_kinds

EXAMPLES = Path(__file__).resolve().parent.parent.parent / "docs" / "contracts" / "examples"


def _doc(*rules: dict[str, Any]) -> dict[str, Any]:
    return {"schema": "krewkal.policy/1", "policy_version": 1, "rules": list(rules)}


def _rule(rid: str, kind: str, action: str, match: dict[str, Any], mode: str = "enforce") -> Any:
    return {
        "id": rid,
        "kind": kind,
        "mode": mode,
        "action": action,
        "severity": "high",
        "message": f"{rid} says no",
        "match": match,
    }


def _shell(command: str, event: str = "pre_tool") -> dict[str, Any]:
    return {"event": event, "tool_name": "shell", "tool_input": {"command": command}}


def test_starter_policy_is_valid_and_has_no_rules() -> None:
    loaded = parse_policy(STARTER_POLICY.encode("ascii"))
    assert loaded.version == 1
    assert loaded.doc["rules"] == []
    assert loaded.sha256.startswith("sha256:")
    assert rule_summary(loaded.doc) == "0 enforce, 0 shadow"


def test_starter_policy_deadline_is_8h_within_the_limit() -> None:
    doc = parse_policy(STARTER_POLICY.encode("ascii")).doc
    assert doc["defaults"]["deadline"] == "8h"
    limits = resolve_limits(doc, None)
    assert limits.deadline == "8h"
    assert duration_minutes(limits.deadline) <= duration_minutes(BUILTIN_MAX_DEADLINE)
    assert not limits.notes  # not lowered: 8h is within limits.deadline


def test_hardened_policy_keeps_the_2h_deadline() -> None:
    doc = parse_policy(hardened_policy().encode("ascii")).doc
    assert doc["defaults"]["deadline"] == "2h"


def test_example_policy_is_valid() -> None:
    loaded = parse_policy((EXAMPLES / "policy.valid.yml").read_bytes())
    assert loaded.version == 3
    assert unevaluated_kinds(loaded.doc) == ["drift"]


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("policy.invalid.*.yml")))
def test_invalid_examples_fail(path: Path) -> None:
    with pytest.raises(PolicyError):
        parse_policy(path.read_bytes())


def test_formatting_and_comments_do_not_change_the_hash() -> None:
    a = parse_policy(b"schema: krewkal.policy/1\npolicy_version: 4\nrules: []\n")
    b = parse_policy(b"# comment\nrules: []\npolicy_version:   4\nschema: 'krewkal.policy/1'\n")
    assert a.sha256 == b.sha256
    assert a.file_sha256 != b.file_sha256


@pytest.mark.parametrize(
    "text",
    [
        b"schema: krewkal.policy/1\npolicy_version: 1\nrules: &r []\nx: *r\n",
        b"schema: !!str krewkal.policy/1\npolicy_version: 1\nrules: []\n",
        b"schema: krewkal.policy/1\npolicy_version: [\n",
        b"\xff\xfe",
        b"schema: krewkal.policy/1\npolicy_version: 1\nrules: []\njudge: {posts: {api_key: x}}\n",
    ],
)
def test_unsafe_or_invalid_yaml_is_refused(text: bytes) -> None:
    with pytest.raises(PolicyError):
        parse_policy(text)


def test_size_limit() -> None:
    with pytest.raises(PolicyError, match="256 KiB"):
        parse_policy(b"#" * (256 * 1024 + 1))


def test_bad_and_slow_patterns_fail_apply() -> None:
    bad = "schema: krewkal.policy/1\npolicy_version: 1\nrules:\n" + (
        "  - {id: bad, kind: command, mode: enforce, action: deny, severity: high,"
        " match: {patterns: ['(unclosed']}}\n"
    )
    with pytest.raises(PolicyError, match="does not compile"):
        parse_policy(bad.encode())
    slow = "schema: krewkal.policy/1\npolicy_version: 1\nrules:\n" + (
        "  - {id: slow, kind: command, mode: enforce, action: deny, severity: high,"
        " match: {patterns: ['(a|aa)+(b|bb)+(c|cc)+(d|dd)+$']}}\n"
    )
    with pytest.raises(PolicyError, match="5 ms"):
        parse_policy(slow.encode())


def test_read_policy_from_workspace(tmp_path: Path) -> None:
    with pytest.raises(PolicyError, match="cannot read"):
        read_policy(tmp_path)
    path = tmp_path / POLICY_REL_PATH
    path.parent.mkdir()
    path.write_text(STARTER_POLICY)
    assert read_policy(tmp_path).version == 1


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("deny", Deny("r says no")),
        ("confirm", Confirm("r says no")),
        ("guide", Guide(reason="r says no", feedback="r says no")),
        ("pause", Deny("r says no", run_effect="pause")),
        ("kill", Deny("r says no", run_effect="kill")),
        ("alert", Proceed()),
    ],
)
def test_command_rule_actions(action: str, expected: Any) -> None:
    doc = _doc(_rule("r", "command", action, {"patterns": [r"\bdeploy\b"]}))
    [match] = evaluate_rules(doc, _shell("make deploy now"))
    assert match.rule_id == "r"
    assert match.action == expected
    assert match.severity is Severity.HIGH
    assert alert_rule_ids([match]) == (["r"] if action == "alert" else [])


def test_command_rules_only_match_shell_tool_calls() -> None:
    doc = _doc(_rule("r", "command", "deny", {"patterns": ["rm -rf"], "ignore_case": True}))
    assert evaluate_rules(doc, _shell("sudo RM -RF /tmp/x"))
    assert evaluate_rules(doc, _shell("ls")) == []
    assert evaluate_rules(doc, _shell("rm -rf x", event="post_tool")) == []
    assert evaluate_rules(doc, {"event": "pre_tool", "tool_name": "file_write"}) == []
    assert evaluate_rules(None, _shell("rm -rf x")) == []


def test_tool_rules_and_mcp_servers() -> None:
    doc = _doc(
        _rule("no-search", "tool", "deny", {"tools": ["web_search"]}, mode="shadow"),
        _rule("ask-db", "tool", "confirm", {"tools": ["mcp"], "mcp_servers": ["db"]}),
    )
    [shadow] = evaluate_rules(doc, {"event": "pre_tool", "tool_name": "web_search"})
    assert shadow.mode == "shadow"
    db = {"event": "permission_request", "tool_name": "mcp", "mcp_server": "db"}
    assert [m.rule_id for m in evaluate_rules(doc, db)] == ["ask-db"]
    other = {"event": "pre_tool", "tool_name": "mcp", "mcp_server": "files"}
    assert evaluate_rules(doc, other) == []


def test_unevaluated_kinds_are_named() -> None:
    doc = _doc(
        _rule("p", "path", "deny", {"globs": [".env"], "ops": ["read"]}),
        _rule("e", "egress", "deny", {"hosts": ["example.com"]}),
        _rule("c", "command", "deny", {"patterns": ["x"]}),
    )
    assert unevaluated_kinds(doc) == []
    artifact = _rule("a", "drift", "alert", {"metric": "non_task_artifact"})
    assert unevaluated_kinds(_doc(artifact)) == []
    off_task = _rule("o", "drift", "alert", {"metric": "off_task"})
    assert unevaluated_kinds(_doc(artifact, off_task)) == ["drift"]
    assert evaluate_rules(doc, {"event": "pre_tool", "tool_name": "file_read"}) == []


def test_packaged_hardened_policy_matches_the_documented_example() -> None:
    # The init --hardened flag writes the packaged copy; it must stay the documented file.
    from krewkal.policy.policy_file import hardened_policy

    root = Path(__file__).resolve().parents[2]
    example = root / "docs" / "contracts" / "examples" / "policy.valid.hardened.yml"
    assert hardened_policy() == example.read_text(encoding="utf-8")
    parse_policy(hardened_policy().encode("utf-8"))
