"""Shell commands whose text only mentions KrewKal (ADR 0027).

Agents doing real work on 2026-12-23 were denied by ``builtin.self_protection`` for shell
commands whose data named KrewKal admin commands or paths: a Python heredoc rewriting a
web page, a ``sed`` edit of a status file, a Python one-liner editing a skill and a
``git commit`` message. Telling data from commands in the shell text was not changed
(see the ADR); these calls stay denied, and the deny now tells the agent to use its
file-edit tool, which writes the same text without a deny. Real admin commands and
writes to protected paths stay denied.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from krewkal.policy import engine
from krewkal.policy.self_protection import (
    REASON,
    SELF_PROTECTION,
    SHELL_REASON,
    Places,
    check,
    shell_violation,
)

WS = "/u/me/work/site"
HOME = "/u/me"
KH = HOME + "/.krewkal"
PLACES = Places(krewkal_home=KH, user_home=HOME, workspace=WS)
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
RUN = engine.RunView("run_01JF8Z0A1B2C3D4E5F6G7H8J9K", "active", NOW + timedelta(hours=2), WS)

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
EVIDENCE = [PY_HEREDOC_PAGE, SED_STATUS, PY_ONE_LINER_SKILL, GIT_COMMIT]

# Real actions that must stay denied whatever the data handling becomes.
STILL_DENIED = [
    "krewkal approve apr_01JF8Z4A5B6C7D8E9F0G1H2J3K",
    "bash -c 'krewkal run resume'",
    'sh -c "krewkal run start tasks/x.md"',
    "python3 -c \"import subprocess; subprocess.run(['krewkal', 'approve', 'apr_1'])\"",
    "python3 - <<'EOF'\nimport os\nos.system('krewkal run resume')\nEOF",
    "cat > ~/.claude/settings.json <<'EOF'\n{}\nEOF",
    "echo '{}' > .krewkal/policy.yml",
    "printf 'x' | tee ~/.krewkal/runs/x",
    'git commit -m "$(krewkal approve apr_1)"',
    "cat ~/.krewkal/store.db",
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


@pytest.mark.parametrize("command", EVIDENCE)
def test_evidence_commands_are_denied_with_file_edit_guidance(command: str) -> None:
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
