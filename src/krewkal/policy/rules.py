"""Policy-file rules evaluated against one hook event (policy.md section 4).

Built: ``command`` rules (Python ``re`` patterns searched in the shell command) and
``tool`` rules (normalized tool names, with optional MCP server names). ``path``,
``egress`` and ``drift`` rules are accepted by ``policy apply`` but are not evaluated yet;
:func:`unevaluated_kinds` names them so the CLI can say so.

The result is a list of :class:`~krewkal.policy.outcomes.Match` for the engine to compose
after the built-in rules. A rule's action maps to an outcome as in policy.md section 4:

=======  ==================================
deny     Deny
confirm  Confirm
guide    Guide (the message is the feedback)
alert    Proceed, plus an alert record
pause    Deny with run effect ``pause``
kill     Deny with run effect ``kill``
=======  ==================================

Command rules can be evaded (section 4.1); presence is the real control.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import cache
from typing import Any

from krewkal.policy.outcomes import Action, Confirm, Deny, Guide, Match, Mode, Proceed, Severity

EVALUATED_KINDS = frozenset({"command", "tool"})
TOOL_EVENTS = frozenset({"pre_tool", "permission_request"})
DEFAULT_MESSAGE = "Blocked by the workspace policy rule {rule_id}."


@cache
def _compiled(pattern: str, ignore_case: bool) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE if ignore_case else 0)


def _action(rule: Mapping[str, Any]) -> Action:
    message = str(rule.get("message") or DEFAULT_MESSAGE.format(rule_id=rule["id"]))
    kind = rule["action"]
    if kind == "deny":
        return Deny(message)
    if kind == "confirm":
        return Confirm(message)
    if kind == "guide":
        return Guide(reason=message, feedback=message)
    if kind == "pause":
        return Deny(message, run_effect="pause")
    if kind == "kill":
        return Deny(message, run_effect="kill")
    return Proceed()


def _command_hit(rule: Mapping[str, Any], event: Mapping[str, Any]) -> bool:
    if event.get("tool_name") != "shell":
        return False
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, Mapping) else None
    if not isinstance(command, str) or not command:
        return False
    ignore_case = bool(rule["match"].get("ignore_case", False))
    return any(_compiled(p, ignore_case).search(command) for p in rule["match"]["patterns"])


def _tool_hit(rule: Mapping[str, Any], event: Mapping[str, Any]) -> bool:
    tool_name = event.get("tool_name")
    if tool_name not in rule["match"]["tools"]:
        return False
    servers = rule["match"].get("mcp_servers")
    if not servers or tool_name != "mcp":
        return True
    return event.get("mcp_server") in servers


def evaluate_rules(doc: Mapping[str, Any] | None, event: Mapping[str, Any]) -> list[Match]:
    """Every rule in the approved policy ``doc`` that matches a tool ``event``."""
    if not doc or event.get("event") not in TOOL_EVENTS:
        return []
    matches: list[Match] = []
    for rule in doc.get("rules", []):
        kind = rule.get("kind")
        hit = (kind == "command" and _command_hit(rule, event)) or (
            kind == "tool" and _tool_hit(rule, event)
        )
        if hit:
            mode: Mode = "shadow" if rule.get("mode") == "shadow" else "enforce"
            matches.append(Match(str(rule["id"]), _action(rule), Severity(rule["severity"]), mode))
    return matches


def unevaluated_kinds(doc: Mapping[str, Any]) -> list[str]:
    """Rule kinds in ``doc`` that this build accepts but does not evaluate."""
    kinds = {str(r.get("kind")) for r in doc.get("rules", [])}
    return sorted(kinds - EVALUATED_KINDS)


def alert_rule_ids(matches: list[Match]) -> list[str]:
    """Rules with action ``alert`` (they proceed but must raise an alert)."""
    return [m.rule_id for m in matches if m.mode == "enforce" and isinstance(m.action, Proceed)]
