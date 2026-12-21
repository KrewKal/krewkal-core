"""Helpers for the Box tests: OTLP lines shaped like Box 0.1.11 output, and profile inputs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from krewkal.integrations.box.profile import PathRule, ProfileInputs, ShimLaunch

ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "box"
CONTRACTS = ROOT / "docs" / "contracts"


def _attr(key: str, value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, list):
        return {
            "key": key,
            "value": {"arrayValue": {"values": [{"stringValue": v} for v in value]}},
        }
    return {"key": key, "value": {"stringValue": value}}


def decision_line(  # noqa: PLR0913 - one record's parts
    *,
    verdict: str = "deny",
    action: str = "fs:read",
    rule: str = "krewkal_home",
    resource: str = "/home/dev/.env",
    run_id: str = "b8c07d3a34c426e4e7d5da255d309c55",
    span_id: str = "3344194cc052287c",
    description: str | None = "Secrets are off limits.",
    extra: dict[str, Any] | None = None,
    drop: tuple[str, ...] = (),
) -> str:
    """One OTLP/JSON export line holding one policy decision log record."""
    attrs: dict[str, Any] = {
        "strands.box.policy.principal": "agent:self",
        "strands.box.policy.action": action,
        "strands.box.policy.resource": resource,
        "strands.box.policy.verdict": verdict,
        "strands.box.policy.cause": "forbidden" if verdict == "deny" else "permitted",
        "strands.box.policy.reason": "a forbid rule matched",
        "strands.box.policy.rule": rule,
        "strands.box.policy.determining.ids": [rule],
    }
    if description is not None:
        attrs["strands.box.policy.description"] = description
    if action.startswith("fs:"):
        attrs["file.path"] = resource
    attrs.update(extra or {})
    for key in drop:
        attrs.pop(key, None)
    batch = {
        "resourceLogs": [
            {
                "resource": {
                    "attributes": [
                        _attr("service.name", "strands-box"),
                        _attr("strands.box.run.id", run_id),
                    ]
                },
                "scopeLogs": [
                    {
                        "scope": {"name": "strands-box.policy"},
                        "logRecords": [
                            {
                                "timeUnixNano": "1797857947068569000",
                                "severityNumber": 13 if verdict == "deny" else 10,
                                "severityText": verdict,
                                "attributes": [_attr(k, v) for k, v in attrs.items()],
                                "spanId": span_id,
                                "eventName": "strands.box.policy.decision",
                            }
                        ],
                    }
                ],
            }
        ]
    }
    return json.dumps(batch)


def inputs(**overrides: Any) -> ProfileInputs:
    """Fixed profile inputs with made-up paths (generation never touches them)."""
    base: dict[str, Any] = {
        "run_id": "run_01JF8Z0A1B2C3D4E5F6G7H8J9K",
        "tool": "claude_code",
        "workspace_root": "/home/dev/proj",
        "user_home": "/home/dev",
        "krewkal_home": "/home/dev/.krewkal",
        "box_home": "/home/dev/.krewkal-box",
        "shim": ShimLaunch(
            python="/opt/py/bin/python3.12",
            python_root="/opt/py",
            package_root="/opt/site-packages",
        ),
        "scope_write": ("src/**",),
        "egress": ("example.com", "*.github.com", "pypi.org:443"),
        "path_rules": (
            PathRule("no-env", (".env", "secrets/**"), ("read", "write"), "Secrets stay put."),
            PathRule("no-ssh", ("~/.ssh/**",), ("read",)),
        ),
        "provider_pack": "@box/bedrock",
        "options": (("claude.host", "bedrock"), ("bedrock.region", "us-east-1")),
        "aws_profile": "dev",
    }
    base.update(overrides)
    return ProfileInputs(**base)
