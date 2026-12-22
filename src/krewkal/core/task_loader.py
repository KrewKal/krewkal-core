"""Reads a task file at run start (docs/contracts/task-file.md).

This is the default :class:`~krewkal.core.seams.TaskLoader`. It covers what ``run start``
needs: the path stays inside the workspace, the size and encoding limits, format
detection, the title, required sections, invisible control characters, and the
``krewkal`` front-matter block validated against ``task-frontmatter.schema.json``.
Injection-pattern hits belong to the safety checks and are not run here.
"""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Literal

import yaml

from krewkal.core import schemas
from krewkal.core.errors import ApiError
from krewkal.core.seams import LoadedTask
from krewkal.policy import acceptance

MAX_TASK_BYTES = 256 * 1024
MAX_FRONT_MATTER_BYTES = 64 * 1024

CODE_TASK_SECTIONS = ("Description", "Technical Requirements", "Acceptance Criteria")
SOP_SECTIONS = ("Overview", "Steps")

#: Category Cf characters that may appear (zero-width joiner inside emoji sequences).
ALLOWED_CF = frozenset({"\u200d"})

_H1 = re.compile(r"^# (?P<title>.+?)\s*$", re.MULTILINE)
_H2 = re.compile(r"^## (?P<name>.+?)\s*$", re.MULTILINE)


def _invalid(*problems: str, hint: str = "") -> ApiError:
    """``task_invalid`` whose message names every problem: the CLI shows the message, so a
    person should not have to guess which section is missing (task-file.md 1.3)."""
    message = "the task file is not valid"
    if problems:
        message += ": " + "; ".join(problems)
    if hint:
        message += f" ({hint})"
    return ApiError("task_invalid", message[:600], problems=list(problems))


class _NoAliasLoader(yaml.SafeLoader):
    """Safe loader that refuses anchors and aliases (task-file.md section 5)."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not allowed")
        event = self.peek_event()  # type: ignore[no-untyped-call]
        anchor = getattr(event, "anchor", None)
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are not allowed")
        return super().compose_node(parent, index)


def _split_front_matter(text: str) -> tuple[str | None, str]:
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---\n", 4)
    if end < 0:
        raise _invalid("front matter starts with --- but is not closed")
    return text[4 : end + 1], text[end + 5 :]


def _parse_front_matter(block: str) -> dict[str, Any] | None:
    if len(block.encode("utf-8")) > MAX_FRONT_MATTER_BYTES:
        raise _invalid("front matter is larger than 64 KiB")
    try:
        data = yaml.load(block, Loader=_NoAliasLoader)  # noqa: S506 - safe loader subclass
    except yaml.YAMLError as exc:
        raise _invalid(f"front matter is not valid YAML: {type(exc).__name__}") from exc
    if data is None:
        return None
    if not isinstance(data, dict):
        raise _invalid("front matter must be a mapping")
    found = schemas.problems("task-frontmatter", data)
    if found:
        raise _invalid(*found)
    block_data = data.get("krewkal")
    return dict(block_data) if isinstance(block_data, dict) else None


def _check_controls(text: str) -> None:
    bad = sorted(
        {f"U+{ord(ch):04X}" for ch in text if unicodedata.category(ch) == "Cf"} - {"U+200D"}
    )
    if bad:
        raise _invalid("invisible or bidirectional control characters: " + ", ".join(bad[:8]))


def resolve_task_path(workspace_root: str, task_path: str) -> tuple[Path, str]:
    """The absolute task file path and its workspace-relative POSIX form.

    Raises ``task_invalid`` when the path leaves the workspace (also through a link).
    """
    root = Path(workspace_root).resolve()
    candidate = Path(task_path)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        rel = resolved.relative_to(root)
    except ValueError as exc:
        raise _invalid("the task file is outside the workspace") from exc
    return resolved, rel.as_posix()


class DefaultTaskLoader:
    """Reads, hashes and checks a task file."""

    def load(self, workspace_root: str, task_path: str) -> LoadedTask:
        """Read the task file once. Raises ``ApiError('task_invalid')``."""
        path, rel = resolve_task_path(workspace_root, task_path)
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError as exc:
            raise _invalid(f"cannot read the task file: {type(exc).__name__}") from exc
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(MAX_TASK_BYTES + 1)
        if len(raw) > MAX_TASK_BYTES:
            raise _invalid("the task file is larger than 256 KiB")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _invalid("the task file is not valid UTF-8") from exc
        _check_controls(text)
        block, body = _split_front_matter(text)
        front = _parse_front_matter(block) if block is not None else None

        heading = _H1.search(body)
        fmt: Literal["code_task", "sop"]
        required: tuple[str, ...]
        if rel.endswith(".sop.md"):
            fmt, required = "sop", SOP_SECTIONS
            if heading is None:
                raise _invalid("an SOP needs a level-1 heading with its title")
            title = heading.group("title")
        elif heading is not None and heading.group("title").startswith("Task:"):
            fmt, required = "code_task", CODE_TASK_SECTIONS
            title = heading.group("title").removeprefix("Task:").strip()
        else:
            raise _invalid(
                "unknown task format: use a code task ('# Task: <name>' with sections "
                + ", ".join(CODE_TASK_SECTIONS)
                + ") or an SOP ('*.sop.md' with sections "
                + ", ".join(SOP_SECTIONS)
                + ")"
            )
        present = {m.group("name") for m in _H2.finditer(body)}
        missing = [name for name in required if name not in present]
        if missing:
            raise _invalid(
                *(f"missing section: {name}" for name in missing),
                hint=f"a {fmt} task file needs " + ", ".join(f"## {n}" for n in required),
            )
        if not title:
            raise _invalid("the title is empty")
        return LoadedTask(
            rel_path=rel,
            sha256="sha256:" + hashlib.sha256(raw).hexdigest(),
            format=fmt,
            title=title[:200],
            front_matter=front,
            size=len(raw),
            text=acceptance.task_text(body, fmt, title)[: 64 * 1024],
            acceptance_criteria=acceptance.acceptance_criteria(body, fmt),
            reference_paths=acceptance.reference_paths(body),
        )
