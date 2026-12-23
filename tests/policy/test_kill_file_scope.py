"""Creating the workspace kill file is never outside the task's scope (ADR 0028).

The wedding gauntlet found that an enforced ``builtin.scope`` denied ``touch
.krewkal/KILL``, so an agent could not stop its own run. Only that exact path, and only a
write, is let through; nothing else under ``.krewkal/`` opens up.
"""

from __future__ import annotations

from typing import Any

import pytest

from krewkal.policy.rules import SCOPE, RuleContext, evaluate_rules
from krewkal.policy.self_protection import Places, check

HOME = "/u/me"
WS = "/u/me/work/app"
CTX = RuleContext(workspace=WS, user_home=HOME, scope_write=("src/**", "tests/**"))
PLACES = Places(krewkal_home=HOME + "/.krewkal", user_home=HOME, workspace=WS)


def _shell(command: str) -> dict[str, Any]:
    return {
        "event": "pre_tool",
        "tool_name": "shell",
        "tool_input": {"command": command},
        "cwd": WS,
    }


def _write(path: str) -> dict[str, Any]:
    return {
        "event": "pre_tool",
        "tool_name": "file_write",
        "tool_input": {"file_path": path, "content": ""},
        "cwd": WS,
    }


def _scope_hit(event: dict[str, Any]) -> bool:
    return any(m.rule_id == SCOPE for m in evaluate_rules(None, event, CTX))


@pytest.mark.parametrize(
    "event",
    [
        _shell("touch .krewkal/KILL"),
        _shell(f"touch {WS}/.krewkal/KILL"),
        _shell(": > .krewkal/KILL"),
        _write(".krewkal/KILL"),
        _write(f"{WS}/.krewkal/KILL"),
    ],
)
def test_creating_the_workspace_kill_file_is_in_scope(event: dict[str, Any]) -> None:
    assert not _scope_hit(event)
    tool_input = event["tool_input"]
    assert check(event["tool_name"], tool_input, WS, PLACES) is None


@pytest.mark.parametrize(
    "event",
    [
        _shell("touch .krewkal/KILL2"),
        _shell("touch .krewkal/policy.yml"),
        _shell("mkdir -p .krewkal/extra"),
        _shell("rm .krewkal/KILL"),
        _write(".krewkal/notes.md"),
        _write("docs/KILL"),
        _write("other/.krewkal/KILL"),
        {
            "event": "pre_tool",
            "tool_name": "file_delete",
            "tool_input": {"file_path": ".krewkal/KILL"},
            "cwd": WS,
        },
    ],
)
def test_nothing_else_under_dot_krewkal_opens_up(event: dict[str, Any]) -> None:
    assert _scope_hit(event)
