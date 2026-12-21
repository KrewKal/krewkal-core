"""Lessons: the fixed-section body, input checks and display (docs/contracts/mcp-tools.md
sections 4 and 5).

A lesson has a title and up to four fixed sections, in this order: Key facts,
Workflows, Decisions, Diagnosis. The layout follows the Strands stash lesson layout
(Apache-2.0); this is KrewKal's own code (NOTICE, docs/PROVENANCE.md). A lesson that does
not fit is refused with a message the agent can act on.

Lifecycle: ``proposed`` (kept by an agent, served to nobody) -> ``approved`` (a person
promoted it with a presence check) or ``rejected``. Only approved lessons are recalled.

This module is pure. :mod:`krewkal.board.service` stores, scans and serves lessons.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from jsonschema import Draft202012Validator

from krewkal.board.tool_schemas import KEEP_INPUT
from krewkal.core.errors import ApiError

LessonStatus = Literal["proposed", "approved", "rejected"]

SECTIONS: tuple[tuple[str, str], ...] = (
    ("key_facts", "Key facts"),
    ("workflows", "Workflows"),
    ("decisions", "Decisions"),
    ("diagnosis", "Diagnosis"),
)
SECTION_KEYS = tuple(key for key, _ in SECTIONS)

FIT_HINT = (
    "Put facts under key_facts, steps under workflows, choices and their reasons under "
    "decisions, and causes of failures under diagnosis."
)

_VALIDATOR = Draft202012Validator(KEEP_INPUT)


def validate_keep(raw: Any, task_id: str) -> dict[str, Any]:
    """Check a ``keep`` input and return ``{title, sections, paths}``. Raises ``ApiError``.

    Sections come back in the fixed order with empty lists left out.
    """
    if not isinstance(raw, dict):
        raise ApiError("invalid_params", "lesson must be an object")
    sections = raw.get("sections")
    if isinstance(sections, dict):
        for key in sections:
            if key not in SECTION_KEYS:
                name = str(key).encode("ascii", "replace").decode("ascii")[:40]
                raise ApiError(
                    "invalid_params",
                    f'"sections.{name}" is not a lesson section. {FIT_HINT}',
                    problems=[f"sections: unknown section {name}"],
                )
    errors = sorted(_VALIDATOR.iter_errors(raw), key=lambda e: list(e.absolute_path))
    if errors:
        found = []
        for error in errors[:16]:
            where = "/".join(str(p) for p in error.absolute_path) or "(root)"
            found.append(f"{where}: {error.message[:160]}".encode("ascii", "replace").decode())
        raise ApiError("invalid_params", "the lesson is not valid. " + FIT_HINT, problems=found)
    if raw["task_id"] != task_id:
        raise ApiError(
            "task_mismatch", f"task_id must be this run's task ({task_id})", task_id=task_id
        )
    ordered = {k: list(raw["sections"][k]) for k in SECTION_KEYS if raw["sections"].get(k)}
    if not ordered:
        raise ApiError("invalid_params", "the lesson has no entries. " + FIT_HINT)
    return {"title": raw["title"], "sections": ordered, "paths": list(raw.get("paths", []))}


def scan_fields(title: str, sections: Mapping[str, Sequence[str]]) -> dict[str, str]:
    """The named fields the safety checks read: the title and every section entry."""
    fields = {"title": title}
    for key in SECTION_KEYS:
        for index, entry in enumerate(sections.get(key, [])):
            fields[f"sections.{key}.{index}"] = entry
    return fields


def rebuild(
    fields: Mapping[str, str], sections: Mapping[str, Sequence[str]]
) -> tuple[str, dict[str, list[str]]]:
    """Put (redacted) fields from :func:`scan_fields` back into a title and sections."""
    out: dict[str, list[str]] = {}
    for key in SECTION_KEYS:
        entries = sections.get(key, [])
        if entries:
            out[key] = [fields[f"sections.{key}.{i}"] for i in range(len(entries))]
    return fields["title"], out


def render_text(title: str, sections: Mapping[str, Sequence[str]], paths: Sequence[str]) -> str:
    """The lesson as fixed-section text, as the person sees it before approving."""
    lines = [f"# {title}"]
    for key, heading in SECTIONS:
        entries = sections.get(key, [])
        if entries:
            lines += ["", f"## {heading}", *(f"- {entry}" for entry in entries)]
    if paths:
        lines += ["", "## Paths", *(f"- {path}" for path in paths)]
    return "\n".join(lines)
