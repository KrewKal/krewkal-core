"""Input and output schemas of the five agent tools (docs/contracts/mcp-tools.md).

The daemon validates ``inbox.read``, ``lesson.keep`` and ``lesson.recall`` params with
these, and the MCP server declares them as each tool's ``inputSchema`` and
``outputSchema``. ``post`` uses ``post.schema.json#/$defs/post_input``, inlined by
:func:`krewkal.core.schemas.inlined` so MCP clients get a self-contained schema.
A test compares the input schemas here with the JSON blocks in mcp-tools.md.
"""

from __future__ import annotations

from typing import Any

POST_ID_PATTERN = "^post_[0-9A-HJKMNP-TV-Z]{26}$"
SECTION_ITEMS: dict[str, Any] = {
    "type": "array",
    "maxItems": 20,
    "items": {"type": "string", "minLength": 1, "maxLength": 400},
}

INBOX_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "cursor": {
            "type": "string",
            "maxLength": 64,
            "description": "Omit to continue from the agent's saved cursor.",
        },
        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
        "thread_id": {"type": "string", "pattern": POST_ID_PATTERN},
    },
}

KEEP_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["task_id", "title", "sections"],
    "properties": {
        "task_id": {"type": "string", "pattern": "^task_[0-9a-f]{12}$"},
        "title": {"type": "string", "minLength": 1, "maxLength": 120, "pattern": "^[^\\r\\n]+$"},
        "sections": {
            "type": "object",
            "additionalProperties": False,
            "minProperties": 1,
            "properties": {
                "key_facts": SECTION_ITEMS,
                "workflows": SECTION_ITEMS,
                "decisions": SECTION_ITEMS,
                "diagnosis": SECTION_ITEMS,
            },
        },
        "paths": {"type": "array", "maxItems": 16, "items": {"type": "string", "maxLength": 256}},
    },
}

RECALL_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "query": {"type": "string", "maxLength": 200},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
    },
}

RUN_STATUS_INPUT: dict[str, Any] = {"type": "object", "additionalProperties": False}

_SCAN = {"enum": ["pass", "flag", "quarantine"]}
_WITHHELD = {"enum": [None, "safety_check", "judge", "author_revoked", "person"]}

POST_OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": ["post_id", "thread_id", "scan", "redacted"],
    "properties": {
        "post_id": {"type": "string"},
        "thread_id": {"type": "string"},
        "scan": _SCAN,
        "redacted": {"type": "boolean"},
    },
}

INBOX_OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": ["items", "next_cursor", "more"],
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["post_id", "kind", "from", "tool", "thread_id", "age_s", "withheld"],
                "properties": {
                    "post_id": {"type": "string"},
                    "kind": {"type": "string"},
                    "from": {"type": "string"},
                    "tool": {"type": "string"},
                    "reported_agent_id": {"type": "string"},
                    "to": {"type": "array", "items": {"type": "string"}},
                    "thread_id": {"type": "string"},
                    "age_s": {"type": "integer"},
                    "scan": {"enum": ["pass", "flag"]},
                    "judge": {"type": "string"},
                    "withheld": _WITHHELD,
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                    "attachments": {"type": "array"},
                },
            },
        },
        "next_cursor": {"type": "string"},
        "more": {"type": "boolean"},
    },
}

KEEP_OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": ["lesson_id", "status", "scan"],
    "properties": {
        "lesson_id": {"type": "string"},
        "status": {"const": "proposed"},
        "scan": _SCAN,
    },
}

RECALL_OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["lesson_id", "approved_by", "source_run_id", "age_s", "withheld"],
                "properties": {
                    "lesson_id": {"type": "string"},
                    "title": {"type": "string"},
                    "approved_by": {"type": "string"},
                    "approved_at": {"type": "string"},
                    "source_run_id": {"type": "string"},
                    "age_s": {"type": "integer"},
                    "withheld": _WITHHELD,
                    "sections": {"type": "object"},
                    "paths": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}

RUN_STATUS_OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": ["run_id", "state"],
    "properties": {
        "run_id": {"type": ["string", "null"]},
        "state": {"enum": ["none", "active", "paused", "killed", "expired", "ended"]},
        "task_id": {"type": "string"},
        "task_title": {"type": "string"},
        "deadline_at": {"type": "string"},
        "seconds_left": {"type": "integer"},
        "you": {"type": "object"},
        "caps": {"type": "object"},
        "channels": {"type": "array", "items": {"type": "string"}},
        "scope_write": {"type": "array", "items": {"type": "string"}},
        "scope_scratch": {"type": "array", "items": {"type": "string"}},
        "members": {
            "description": "Active members of the run; use their agent_ref in a handoff's 'to'.",
            "type": "array",
            "items": {
                "type": "object",
                "required": ["agent_ref", "tool"],
                "properties": {
                    "agent_ref": {"type": "string"},
                    "tool": {"type": "string"},
                    "reported_agent_id": {"type": "string"},
                    "agent_type": {"type": "string"},
                },
            },
        },
    },
}
