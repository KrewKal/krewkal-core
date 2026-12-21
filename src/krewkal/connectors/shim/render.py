"""Write a decision back in each tool's own format (hook-events.md section 5).

Stdlib only. KrewKal never answers "allow" to Claude Code or Codex, so it never skips the
tool's own permission prompt (threat model X10): proceed means "no objection" and is an
empty answer with exit 0. Cursor's permission hooks take an explicit answer.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

FAIL_CLOSED_REASON = "KrewKal could not check this call, so it is blocked. Run `krewkal doctor`."
TRANSFORM_REASON = "KrewKal could not apply a required change to this call."
KILL_REASON = (
    "A KrewKal kill switch is set for this work, so every tool call is blocked. Stop and "
    "tell the person."
)
MAX_CONTEXT = 9000
_BLOCKING = frozenset({"deny", "guide", "confirm"})
_CLAUDE_STYLE = frozenset({"claude_code", "codex"})


@dataclass(frozen=True)
class Answer:
    """What the shim writes and the exit code it returns."""

    stdout: str = ""
    stderr: str = ""
    code: int = 0


def _ascii(text: str, limit: int = 1800) -> str:
    flat = " ".join(text.split())
    return flat.encode("ascii", "replace").decode("ascii")[:limit]


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def message_for(decision: Mapping[str, object]) -> str:
    """Reason, plus feedback for guide."""
    reason = str(decision.get("reason") or "Blocked by KrewKal policy.")
    feedback = decision.get("feedback")
    if decision.get("outcome") == "guide" and isinstance(feedback, str) and feedback:
        reason = f"{reason} {feedback}"
    return _ascii(reason)


def policy_answer(tool: str, raw_event: str, decision: Mapping[str, object]) -> Answer:
    """Render a valid decision for a policy hook."""
    outcome = decision.get("outcome")
    if outcome == "transform":
        return deny_answer(tool, raw_event, TRANSFORM_REASON)
    if outcome == "proceed":
        if tool == "cursor":
            return Answer(stdout=_dump({"permission": "allow"}))
        return Answer()
    if outcome in _BLOCKING:
        return deny_answer(tool, raw_event, message_for(decision))
    return fail_closed(tool)


def deny_answer(tool: str, raw_event: str, message: str) -> Answer:
    """A deny in the tool's format."""
    message = _ascii(message)
    if tool in _CLAUDE_STYLE and raw_event == "PreToolUse":
        body = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": message,
            }
        }
        return Answer(stdout=_dump(body))
    if tool == "cursor":
        answer = {"permission": "deny", "agent_message": message, "user_message": message[:200]}
        return Answer(stdout=_dump(answer))
    # Kiro CLI and Kiro Crew PreToolUse (exit 2 blocks on both Kiro CLI engines; JSON deny
    # works on v3 only) and PermissionRequest in every tool: stderr and exit 2.
    return Answer(stderr=message + "\n", code=2)


def fail_closed(tool: str) -> Answer:
    """The fail-closed error answer (section 5, last row)."""
    if tool == "cursor":
        body = {
            "permission": "deny",
            "agent_message": FAIL_CLOSED_REASON,
            "user_message": FAIL_CLOSED_REASON,
        }
        return Answer(stdout=_dump(body), code=2)
    return Answer(stderr=FAIL_CLOSED_REASON + "\n", code=2)


def context_answer(tool: str, raw_event: str, context: str) -> Answer:
    """Session context; empty context means no output at all."""
    text = context.strip()[:MAX_CONTEXT]
    if not text or tool == "cursor":
        return Answer()
    if tool == "claude_code":
        body = {"hookSpecificOutput": {"hookEventName": raw_event, "additionalContext": text}}
        return Answer(stdout=_dump(body))
    return Answer(stdout=text + "\n")
