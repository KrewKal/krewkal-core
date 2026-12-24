"""Shell commands whose text only mentions KrewKal (ADR 0027, ADR 0028 decision 1).

Agents doing real work on 2026-12-23 were denied by ``builtin.self_protection`` for shell
commands whose data named KrewKal admin commands or paths: heredocs written to ordinary
files, ``sed`` edits of a status file, grep patterns and ``git commit`` messages. ADR 0028
decision 1 reads text the shell only prints, searches for, commits or writes to an ordinary
file as data (``shell_data.code_view``), so those calls are allowed. Python code is never
data, so Python heredocs and one-liners that mention KrewKal stay denied and keep the
file-edit hint. Real admin commands and writes to protected paths stay denied.

The hook-disabling key of Claude Code is built from parts below so that this file does not
name it while older installs still deny any written content that does.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from krewkal.policy import engine
from krewkal.policy.self_protection import (
    REASON,
    SELF_PROTECTION,
    SHELL_REASON,
    Places,
    agent_settings_file,
    check,
    shell_violation,
)

WS = "/u/me/work/site"
HOME = "/u/me"
KH = HOME + "/.krewkal"
PLACES = Places(krewkal_home=KH, user_home=HOME, workspace=WS)
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
RUN = engine.RunView("run_01JF8Z0A1B2C3D4E5F6G7H8J9K", "active", NOW + timedelta(hours=2), WS)

HOOKS_OFF = "disable" + "All" + "Hooks"

PAGE_COPY = (
    "<p>An agent that tries krewkal approve is refused. Only you can run "
    "krewkal run resume or krewkal run start in your own terminal.</p>"
)
SKILL_TEXT = (
    "KrewKal keeps its files in ~/.krewkal and its hooks in .claude/settings.json; "
    "agents never edit either."
)

# -- the commands, in the shape the agents wrote them ----------------------------------------

PY_HEREDOC_PAGE = (
    "python3 - <<'EOF'\n"
    "from pathlib import Path\n"
    "p = Path('site/index.html')\n"
    "s = p.read_text()\n"
    f"s = s.replace('<!-- copy -->', '{PAGE_COPY}')\n"
    "p.write_text(s)\n"
    "EOF"
)
SED_STATUS = (
    "sed -i '' 's/^Admin commands:.*/Admin commands: krewkal approve, krewkal run resume, "
    "krewkal policy apply (people only)./' docs/STATUS.md"
)
PY_ONE_LINER_SKILL = (
    "python3 -c \"import pathlib; p = pathlib.Path('skills/krewkal/SKILL.md'); "
    f"p.write_text(p.read_text().replace('OLD', '{SKILL_TEXT}'))\""
)
GIT_COMMIT = (
    'git add -A && git commit -m "docs: say install puts KREWKAL_HOME at ~/.krewkal" 2>&1 | tail -3'
)

# Field denies (FIELD-REPORT section 2.2 and the 2026-12-23 sessions) that are only data.
DATA_ONLY = [
    SED_STATUS,
    GIT_COMMIT,
    "cat >> .gitignore <<'EOF'\n.krewkal/\n.mcp.json\nEOF",
    "cat > build.sh <<'EOF'\n#!/bin/sh\n# First: krewkal run start TASK.md\nmake all\nEOF",
    "cat >> lead.md <<E\nThe MCP server lives in .mcp.json; ask the person to edit it.\nE",
    "tee docs/notes.md <<'EOF'\nOnly a person runs krewkal approve or krewkal run resume.\nEOF",
    'git commit -m "Fix false denies: sed -i next to .krewkal/policy.yml and .claude/settings"',
    "git commit -F - <<'EOF'\ndocs: explain krewkal run end\n\nKREWKAL_HOME is ~/.krewkal.\nEOF",
    "grep -rn 'krewkal approve' docs/",
    "rg 'krewkal run resume' README.md",
    "grep -rn -e 'KREWKAL_HOME' -e '.claude/settings.json' src/",
    "echo $KREWKAL_HOME",
    "echo 'run krewkal run resume in your own terminal'",
    "printf 'krewkal approve %s\\n' apr_1",
    "git commit -m 'docs: explain krewkal run end'",
]

# Python is code, never data: these keep the deny with the file-edit hint.
PYTHON_EVIDENCE = [PY_HEREDOC_PAGE, PY_ONE_LINER_SKILL]

_B64_APPROVE = base64.b64encode(b"krewkal approve apr_1").decode()

# Real actions that must stay denied whatever the data handling becomes.
STILL_DENIED = [
    "krewkal approve apr_01JF8Z4A5B6C7D8E9F0G1H2J3K",
    "bash -c 'krewkal run resume'",
    'sh -c "krewkal run start tasks/x.md"',
    "eval 'krewkal approve apr_1'",
    "echo apr_1 | xargs krewkal approve",
    "echo 'krewkal approve apr_1' | sh",
    "echo 'krewkal approve apr_1' | bash",
    "K=krewkal; $K approve apr_1",
    f"echo {_B64_APPROVE} | base64 -d | sh",
    "python3 -c \"import subprocess; subprocess.run(['krewkal', 'approve', 'apr_1'])\"",
    "python3 - <<'EOF'\nimport os\nos.system('krewkal run resume')\nEOF",
    "cat > ~/.claude/settings.json <<'EOF'\n{}\nEOF",
    "cat <<'EOF' > ~/.krewkal/policy.yml\nrules: []\nEOF",
    "echo '{}' > .krewkal/policy.yml",
    "printf 'x' | tee ~/.krewkal/runs/x",
    "grep -rn x src > ~/.claude/settings.json",
    "sed -i '' 's/deny/allow/' .krewkal/policy.yml",
    "echo ok && rm -rf ~/.krewkal",
    "mv ~/.krewkal ~/.krewkal.bak",
    "chmod 000 ~/.claude/settings.json",
    'git commit -m "$(krewkal approve apr_1)"',
    'echo "$(krewkal approve apr_1)"',
    "echo `krewkal approve apr_1`",
    "pkill krewkald",
    "launchctl bootout gui/501/dev.krewkal.krewkald",
    "cat ~/.krewkal/store.db",
    "echo '{\"" + HOOKS_OFF + "\": true}' > ~/.claude/settings.local.json",
    # Printed words that glob list the directory they name.
    "echo ~/.krewkal/*",
    "printf '%s\\n' ~/.krewkal/keys/*",
    "echo ~/.krewkal/ke?",
    "echo ~/.krewkal/[k]ey",
]


def _event(tool_name: str, **tool_input: Any) -> dict[str, Any]:
    return {
        "schema": "krewkal.hook_event/1",
        "event": "pre_tool",
        "path": "policy",
        "tool": "claude_code",
        "session_id": "s1",
        "agent_id": "main",
        "cwd": WS,
        "tool_name": tool_name,
        "tool_name_raw": "Bash" if tool_name == "shell" else "Write",
        "tool_input": tool_input,
        "received_at": "2026-12-23T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }


def _decide(event: dict[str, Any]) -> dict[str, Any]:
    decision, _ = engine.decide(engine.EngineInput(event, RUN, PLACES, NOW))
    return decision


@pytest.mark.parametrize("command", DATA_ONLY)
def test_text_that_only_mentions_krewkal_is_allowed(command: str) -> None:
    assert shell_violation(command, PLACES) is None
    assert check("shell", {"command": command}, WS, PLACES) is None


@pytest.mark.parametrize("command", PYTHON_EVIDENCE)
def test_python_code_is_never_data_and_keeps_the_file_edit_hint(command: str) -> None:
    assert shell_violation(command, PLACES) is not None
    decision = _decide(_event("shell", command=command))
    assert decision["outcome"] == "deny"
    assert decision["rule_ids"] == [SELF_PROTECTION]
    assert decision["reason"] == SHELL_REASON
    assert "use your file-edit tool instead of a shell command" in decision["reason"]


@pytest.mark.parametrize("command", STILL_DENIED)
def test_real_admin_commands_and_protected_writes_stay_denied(command: str) -> None:
    assert shell_violation(command, PLACES) is not None
    assert _decide(_event("shell", command=command))["outcome"] == "deny"


@pytest.mark.parametrize(
    ("tool_name", "tool_input"),
    [
        ("file_write", {"file_path": WS + "/site/index.html", "content": PAGE_COPY}),
        (
            "file_edit",
            {
                "file_path": WS + "/docs/STATUS.md",
                "old_string": "Admin commands: TBD",
                "new_string": "Admin commands: krewkal approve, krewkal run resume.",
            },
        ),
        ("file_edit", {"file_path": "skills/krewkal/SKILL.md", "new_string": SKILL_TEXT}),
    ],
)
def test_the_file_edit_route_the_message_names_is_allowed(
    tool_name: str, tool_input: dict[str, Any]
) -> None:
    assert check(tool_name, tool_input, WS, PLACES) is None
    assert _decide(_event(tool_name, **tool_input))["outcome"] != "deny"


def test_file_tool_denials_keep_the_plain_reason() -> None:
    event = _event("file_write", file_path=KH + "/config.toml", content="x")
    decision = _decide(event)
    assert decision["outcome"] == "deny"
    assert decision["reason"] == REASON
    assert "file-edit tool" not in decision["reason"]


# -- the hook-disabling key in written content (ADR 0028) -------------------------------------


@pytest.mark.parametrize(
    ("tool_name", "tool_input"),
    [
        (
            "file_write",
            {
                "file_path": WS + "/docs/adr/0021-hooks.md",
                "content": f"Self-protection denies any write that sets `{HOOKS_OFF}`.",
            },
        ),
        (
            "file_edit",
            {
                "file_path": WS + "/src/krewkal/policy/self_protection.py",
                "old_string": "x = 1",
                "new_string": f'_KEY = re.compile(r"{HOOKS_OFF}")',
            },
        ),
        (
            "file_write",
            {"file_path": HOME + "/plans/LAUNCH-PLAN.md", "content": f"Never set {HOOKS_OFF}."},
        ),
        (
            "file_write",
            {"file_path": WS + "/tests/fixtures/settings_case.py", "content": HOOKS_OFF},
        ),
    ],
)
def test_naming_the_hooks_off_key_outside_settings_files_is_allowed(
    tool_name: str, tool_input: dict[str, Any]
) -> None:
    assert check(tool_name, tool_input, WS, PLACES) is None
    assert _decide(_event(tool_name, **tool_input))["outcome"] != "deny"


@pytest.mark.parametrize(
    "path",
    [
        HOME + "/.claude/settings.json",
        HOME + "/.claude/settings.local.json",
        WS + "/.claude/settings.json",
        WS + "/.claude/hooks-notes.json",
        WS + "/sub/.claude/agents/x.md",
        HOME + "/.kiro/settings/cli.json",
        HOME + "/.codex/hooks.json",
        HOME + "/.cursor/other.json",
        "/Library/Application Support/ClaudeCode/managed-settings.json",
        "/etc/cursor/hooks.json",
        WS + "/settings.backup.json",
        WS + "/.mcp.json",
        # The default macOS file system ignores case.
        WS + "/.CLAUDE/SETTINGS.JSON",
        WS + "/.Claude/hooks-notes.json",
    ],
)
def test_setting_the_hooks_off_key_in_an_agent_settings_file_stays_denied(path: str) -> None:
    assert agent_settings_file(path)
    tool_input = {"file_path": path, "content": '{"' + HOOKS_OFF + '": true}'}
    found = check("file_write", tool_input, WS, PLACES)
    assert found is not None
    assert found[0] == SELF_PROTECTION
    assert _decide(_event("file_write", **tool_input))["outcome"] == "deny"


def test_hooks_off_key_without_a_target_and_in_mcp_input_stays_denied() -> None:
    assert check("file_write", {"content": HOOKS_OFF}, WS, PLACES) is not None
    assert check("mcp", {"value": {"k": HOOKS_OFF}}, WS, PLACES) is not None
    assert check("other", {"text": HOOKS_OFF}, WS, PLACES) is not None


@pytest.mark.parametrize(
    "path",
    [WS + "/docs/hooks.md", WS + "/README.md", WS + "/src/settings.py", HOME + "/notes.txt"],
)
def test_ordinary_files_are_not_agent_settings_files(path: str) -> None:
    assert not agent_settings_file(path)
