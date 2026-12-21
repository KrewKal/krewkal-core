"""Map each tool's hook payload to one normalized event (hook-events.md sections 2 and 3).

Stdlib only. Vendor facts marked [verify] in the contract are mapped here on the best
available reading and must pass the live tool matrix before external copy relies on them.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

MAX_STRING = 8 * 1024
TOOLS = ("claude_code", "codex", "cursor", "kiro_cli")
PATHS = ("context", "policy", "observe")


class NormalizeError(ValueError):
    """The payload cannot be mapped; policy paths treat this as fail-closed."""


# Raw event name -> normalized event, per tool (section 3).
_EVENTS: dict[str, dict[str, str]] = {
    "claude_code": {
        "SessionStart": "session_start",
        "SubagentStart": "subagent_start",
        "PreToolUse": "pre_tool",
        "PermissionRequest": "permission_request",
        "PostToolUse": "post_tool",
        "TaskCreated": "task_created",
        "TaskCompleted": "task_completed",
        "TeammateIdle": "teammate_idle",
        "SubagentStop": "subagent_stop",
        "Stop": "stop",
        "UserPromptSubmit": "user_prompt",
        "SessionEnd": "session_end",
    },
    "codex": {
        "SessionStart": "session_start",
        "SubagentStart": "subagent_start",
        "SubagentStop": "subagent_stop",
        "PreToolUse": "pre_tool",
        "PermissionRequest": "permission_request",
        "PostToolUse": "post_tool",
        "UserPromptSubmit": "user_prompt",
        "Stop": "stop",
        "SessionEnd": "session_end",
    },
    "cursor": {
        "beforeShellExecution": "pre_tool",
        "beforeMCPExecution": "pre_tool",
        "beforeReadFile": "pre_tool",
        "preToolUse": "pre_tool",
        "subagentStart": "subagent_start",
        "postToolUse": "post_tool",
        "stop": "stop",
    },
    "kiro_cli": {
        "SessionStart": "session_start",
        "AgentSpawn": "session_start",
        "PreToolUse": "pre_tool",
        "PermissionRequest": "permission_request",
        "PostToolUse": "post_tool",
        "SubagentStop": "subagent_stop",
        "SessionEnd": "session_end",
    },
}

_CLAUDE_TOOLS = {
    "Bash": "shell",
    "PowerShell": "shell",
    "Read": "file_read",
    "Glob": "file_read",
    "Grep": "file_read",
    "Write": "file_write",
    "Edit": "file_edit",
    "MultiEdit": "file_edit",
    "NotebookEdit": "file_edit",
    "WebFetch": "web_fetch",
    "WebSearch": "web_search",
    "Agent": "subagent_spawn",
    "Task": "subagent_spawn",
    "SendMessage": "send_message",
}
_CODEX_TOOLS = {"Bash": "shell", "apply_patch": "file_edit"}
# [verify] Cursor preToolUse and Kiro CLI tool names are not confirmed by official pages.
_CURSOR_TOOLS = {
    "Shell": "shell",
    "Read": "file_read",
    "Write": "file_write",
    "Edit": "file_edit",
    "StrReplace": "file_edit",
    "Delete": "file_delete",
}
_KIRO_TOOLS = {
    "execute_bash": "shell",
    "executeBash": "shell",
    "shell": "shell",
    "fs_read": "file_read",
    "read": "file_read",
    "fs_write": "file_write",
    "write": "file_write",
}


def raw_events(tool: str) -> dict[str, str]:
    """Raw event names a tool may send, mapped to normalized names."""
    return dict(_EVENTS.get(tool, {}))


def _cut(value: Any) -> tuple[Any, bool]:
    """Cut strings over 8 KiB, recursively. Returns (value, truncated)."""
    if isinstance(value, str):
        return (value[:MAX_STRING], True) if len(value) > MAX_STRING else (value, False)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        cut = False
        for key, item in value.items():
            out[str(key)], flag = _cut(item)
            cut = cut or flag
        return out, cut
    if isinstance(value, list):
        items = []
        cut = False
        for item in value:
            new, flag = _cut(item)
            items.append(new)
            cut = cut or flag
        return items, cut
    return value, False


def _text(payload: dict[str, Any], key: str, limit: int) -> str | None:
    value = payload.get(key)
    if isinstance(value, str) and value:
        return value[:limit]
    return None


def _now() -> str:
    ns = time.time_ns()
    secs, rem = divmod(ns, 1_000_000_000)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(secs)) + f".{rem // 1_000_000:03d}Z"


def _split_mcp(name: str) -> tuple[str, str] | None:
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3 and parts[1]:
            return parts[1][:64], parts[2]
    return None


def _tool_fields(  # noqa: PLR0912
    tool: str, raw_event: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """``tool_name``, ``tool_name_raw``, ``tool_input`` and friends for tool events."""
    out: dict[str, Any] = {}
    tool_input: Any = payload.get("tool_input")
    if tool == "cursor" and raw_event == "beforeShellExecution":
        name_raw, name = raw_event, "shell"
        tool_input = {"command": payload.get("command", "")}
    elif tool == "cursor" and raw_event == "beforeReadFile":
        name_raw, name = raw_event, "file_read"
        tool_input = {"file_path": payload.get("file_path", "")}
        content = payload.get("content")
        if isinstance(content, str):
            digest = hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()
            tool_input["_krewkal_content_sha256"] = "sha256:" + digest
    elif tool == "cursor" and raw_event == "beforeMCPExecution":
        name_raw, name = str(payload.get("tool_name") or raw_event), "mcp"
        server = _text(payload, "mcp_server_name", 64)
        if server:
            out["mcp_server"] = server
        if isinstance(tool_input, str):
            try:
                tool_input = json.loads(tool_input)
            except ValueError:
                tool_input = {"raw": tool_input}
    else:
        name_raw = str(payload.get("tool_name") or "")
        table = {
            "claude_code": _CLAUDE_TOOLS,
            "codex": _CODEX_TOOLS,
            "cursor": _CURSOR_TOOLS,
            "kiro_cli": _KIRO_TOOLS,
        }[tool]
        mcp = _split_mcp(name_raw)
        if mcp is not None:
            name = "mcp"
            out["mcp_server"] = mcp[0]
        elif tool == "kiro_cli" and name_raw.startswith("@") and "/" in name_raw:
            name = "mcp"
            out["mcp_server"] = name_raw[1:].split("/", 1)[0][:64]
        else:
            name = table.get(name_raw, "other")
    if tool_input is None:
        tool_input = {}
    if not isinstance(tool_input, dict):
        tool_input = {"value": tool_input}
    server_info = payload.get("mcp_server")
    if isinstance(server_info, dict) and isinstance(server_info.get("source"), str):
        tool_input = {**tool_input, "_krewkal_mcp_source": server_info["source"][:128]}
    out["tool_name"] = name
    out["tool_name_raw"] = (name_raw or "unknown")[:128]
    out["tool_input"] = tool_input
    use_id = _text(payload, "tool_use_id", 128)
    if use_id:
        out["tool_use_id"] = use_id
    return out


def normalize(  # noqa: PLR0912, PLR0913, PLR0915
    tool: str,
    raw_event: str,
    path: str,
    raw: bytes,
    *,
    tool_version: str | None = None,
    fallback_cwd: str | None = None,
) -> dict[str, Any]:
    """Build a ``krewkal.hook_event/1`` object. Raises ``NormalizeError``."""
    if tool not in TOOLS:
        raise NormalizeError(f"unknown tool {tool!r}")
    if path not in PATHS:
        raise NormalizeError(f"unknown path {path!r}")
    event = _EVENTS[tool].get(raw_event)
    if event is None:
        raise NormalizeError(f"unknown {tool} event {raw_event!r}")
    try:
        payload = json.loads(raw.decode("utf-8")) if raw.strip() else {}
    except (UnicodeDecodeError, ValueError) as exc:
        raise NormalizeError("payload is not JSON") from exc
    if not isinstance(payload, dict):
        raise NormalizeError("payload is not a JSON object")
    if event in ("pre_tool", "permission_request") and path != "policy":
        raise NormalizeError("tool permission events must use the policy path")
    if event == "session_start" and path != "context":
        raise NormalizeError("session start must use the context path")

    session = _text(payload, "conversation_id" if tool == "cursor" else "session_id", 128)
    cwd = _text(payload, "cwd", 1024)
    if tool == "cursor" and not cwd:
        roots = payload.get("workspace_roots")
        if isinstance(roots, list) and roots and isinstance(roots[0], str):
            cwd = roots[0][:1024]
    if not cwd or not cwd.startswith("/"):
        cwd = fallback_cwd if fallback_cwd is not None else os.getcwd()
    if not cwd.startswith("/"):
        raise NormalizeError("no absolute working directory")

    if tool == "claude_code":
        agent_id = _text(payload, "agent_id", 128) or "main"
    elif tool == "cursor" and raw_event == "subagentStart":
        agent_id = _text(payload, "subagent_id", 128) or "unknown"
    else:
        agent_id = _text(payload, "agent_id", 128) or "unknown"

    out: dict[str, Any] = {
        "schema": "krewkal.hook_event/1",
        "event": event,
        "path": path,
        "tool": tool,
        "raw_event_name": raw_event[:64],
        "session_id": session or "unknown",
        "agent_id": agent_id,
        "cwd": cwd,
        "received_at": _now(),
        "raw_sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "truncated": False,
    }
    if tool_version:
        out["tool_version"] = tool_version[:64]
    agent_type = _text(payload, "subagent_type" if tool == "cursor" else "agent_type", 128)
    if agent_type:
        out["agent_type"] = agent_type
    parent = _text(
        payload, "parent_conversation_id" if tool == "cursor" else "parent_agent_id", 128
    )
    if parent:
        out["parent_agent_id"] = parent
    if tool == "claude_code":
        mode = _text(payload, "permission_mode", 64)
        if mode:
            out["permission_mode"] = mode
    model = _text(payload, "subagent_model" if tool == "cursor" else "model", 128)
    if model and tool in ("codex", "cursor"):
        out["model"] = model
    if event in ("pre_tool", "post_tool", "permission_request"):
        fields = _tool_fields(tool, raw_event, payload)
        fields["tool_input"], cut = _cut(fields["tool_input"])
        out.update(fields)
        out["truncated"] = cut
    return out
