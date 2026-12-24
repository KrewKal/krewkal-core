"""Approved lessons in session context (mcp-tools.md section 5.1, ADR 0024).

Agents rarely call ``recall`` on their own, so the daemon also hands approved lessons to
each new session and subagent through the tools' context hooks (``hook.context``,
hook-events.md section 3). The rules are the same as for ``recall``:

- only ``approved`` lessons of the run's own workspace;
- each lesson is checked against its content hash and re-checked with the current
  safety checks at delivery; a lesson that does not pass is left out (its id is never
  shown), and only counted;
- lessons are delivered as quoted, attributed data with the lesson preamble.

Selection: lessons that match the task's title and text (best match first, through the
blind index), then the newest approved lessons, up to ``board.inject_lessons.max_lessons``
lessons and ``max_chars`` characters (policy.md section 2). A lesson that does not fit in
the budget is skipped, so the text is never cut inside a lesson.

Each injection that handed out or held back at least one lesson writes one content-free
``lesson.recalled`` record with ``krewkal.lesson.source: injection``, so ``krewkal report``
counts it. If the record cannot be written, nothing is injected: no lesson reaches an agent
without its record. The context path fails open, so every error here means "no lessons".
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from krewkal.board import lessons as lesson_rules
from krewkal.board.run import Run, RunState
from krewkal.core.handlers import pinned_policy_doc
from krewkal.core.ids import parse_ts
from krewkal.core.seams import DAEMON, Actor
from krewkal.guard import Verdict, check_fields
from krewkal.guard.quoting import LESSON_PREAMBLE, QuotedLesson, render_lesson
from krewkal.recorder import content_hash

if TYPE_CHECKING:
    from krewkal.core.daemon import Daemon

DEFAULT_MAX_LESSONS = 5
DEFAULT_MAX_CHARS = 4000
MAX_LESSONS = 20
MAX_CHARS = 8000
#: How many approved lessons are looked at, at most, before the budget is applied.
CANDIDATES = 60
MAX_QUERY_TERMS = 16
#: Lessons go to new sessions and subagents only, never into a mid-run digest.
LESSON_EVENTS = frozenset({"session_start", "subagent_start"})
HEADER = (
    "Approved lessons for this repository, from earlier KrewKal runs ({shown} shown; "
    "call the KrewKal recall tool with a query for more):"
)

_WORD = re.compile(r"[a-z0-9_]+")
_STOP_WORDS = """
    the and for with from that this into onto than then them they their there these those
    are was were been being have has had not but all any can could should would will shall
    may might must use uses used using add adds added make makes made when what which who
    whom where why how each every some such only also very more most other our your you
    task tasks description technical requirements acceptance criteria file files
    code new one two out off per via about after before over under again
"""
_STOP = frozenset(_STOP_WORDS.split())


@dataclass(frozen=True)
class InjectLimits:
    """``board.inject_lessons`` from the run's pinned policy, with defaults."""

    max_lessons: int = DEFAULT_MAX_LESSONS
    max_chars: int = DEFAULT_MAX_CHARS


def limits_from_policy(policy_doc: Mapping[str, Any] | None) -> InjectLimits:
    """The run's injection limits; 0 for either turns injection off."""
    board = policy_doc.get("board") if isinstance(policy_doc, Mapping) else None
    inject = board.get("inject_lessons") if isinstance(board, Mapping) else None
    if not isinstance(inject, Mapping):
        return InjectLimits()

    def _bounded(key: str, default: int, top: int) -> int:
        value = inject.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            return default
        return max(0, min(value, top))

    return InjectLimits(
        max_lessons=_bounded("max_lessons", DEFAULT_MAX_LESSONS, MAX_LESSONS),
        max_chars=_bounded("max_chars", DEFAULT_MAX_CHARS, MAX_CHARS),
    )


def task_query(title: str, text: str) -> str:
    """Up to 16 distinct content words of the task, title words first."""
    seen: dict[str, None] = {}
    for word in _WORD.findall(f"{title}\n{text}".lower()):
        if len(word) < 3 or word in _STOP or word.isdigit():
            continue
        seen.setdefault(word, None)
        if len(seen) >= MAX_QUERY_TERMS:
            break
    return " ".join(seen)


def _approved_here(item: Any, root: str) -> bool:
    return bool(item.attrs.get("status") == "approved" and item.attrs.get("root_sha256") == root)


def candidates(daemon: Daemon, run: Run, query: str) -> list[Any]:
    """Approved lessons of the run's workspace: task matches first, then newest first."""
    store = daemon.store
    root = run.workspace_root_sha256
    found: list[Any] = []
    seen: set[str] = set()
    if query:
        for hit in store.search_content(query, kind="lesson", limit=500):
            if _approved_here(hit, root) and hit.item_id not in seen:
                found.append(hit)
                seen.add(hit.item_id)
            if len(found) >= CANDIDATES:
                return found
    metas = store.list_content_meta(
        "lesson",
        newest_first=True,
        limit=CANDIDATES,
        attr_equals={"status": "approved", "root_sha256": root},
    )
    for meta in metas:
        if meta.item_id in seen:
            continue
        item = store.get_content(meta.item_id)
        if item is not None and _approved_here(item, root):
            found.append(item)
            seen.add(item.item_id)
        if len(found) >= CANDIDATES:
            break
    return found


def _fields(content: Mapping[str, Any]) -> dict[str, str]:
    fields = lesson_rules.scan_fields(content["title"], content["sections"])
    for index, path in enumerate(content.get("paths", [])):
        fields[f"paths.{index}"] = path
    return fields


def _safe_content(item: Any) -> dict[str, Any] | None:
    """The lesson content if it matches its hash and passes the safety checks now."""
    try:
        content: dict[str, Any] = json.loads(item.body)
        if content_hash(content) != item.attrs.get("content_sha256"):
            return None
        current, _cleaned, _ = check_fields(_fields(content))
    except (ValueError, KeyError, TypeError):
        return None
    return content if current.verdict is Verdict.PASS else None


def _actor(run: Run, event: Mapping[str, Any]) -> Actor:
    for member in run.members:
        if member.session_id == event.get("session_id") and member.tool == event.get("tool"):
            return Actor(kind="agent", agent_ref=member.agent_ref, tool=member.tool)
    return DAEMON


@dataclass(frozen=True)
class Injection:
    """What one context hook gets: the text and the ids behind it."""

    text: str
    lesson_ids: tuple[str, ...]
    withheld: int


def select(daemon: Daemon, run: Run, limits: InjectLimits, budget: int) -> Injection:
    """Pick, re-check and render lessons within ``limits`` and ``budget`` characters."""
    max_chars = min(limits.max_chars, budget)
    if limits.max_lessons <= 0 or max_chars <= 0:
        return Injection("", (), 0)
    stored = daemon.store.run_context(run.run_id) or {}
    # An automatic run's task line from the person's first prompt leads (ADR 0030).
    prompt_task = stored.get("prompt_task")
    title = prompt_task if isinstance(prompt_task, str) and prompt_task else run.task.title
    query = task_query(title, str(stored.get("task_text", "")))
    now = daemon.clock.now()
    blocks: list[str] = []
    ids: list[str] = []
    withheld = 0
    fixed = len(HEADER) + 16 + len(LESSON_PREAMBLE) + 4
    used = fixed
    for item in candidates(daemon, run, query):
        if len(ids) >= limits.max_lessons:
            break
        content = _safe_content(item)
        if content is None:
            withheld += 1
            continue
        approved_at = str(item.attrs.get("approved_at") or item.created_at)
        age = max(0, int((now - parse_ts(approved_at)).total_seconds()))
        block = render_lesson(
            QuotedLesson(
                lesson_id=item.item_id,
                title=content["title"],
                approved_by=str(item.attrs.get("approved_by") or "self"),
                source_run=str(item.run_id),
                age_s=age,
                sections=content["sections"],
                paths=content.get("paths", []),
            )
        )
        if used + len(block) + 2 > max_chars:
            continue
        blocks.append(block)
        ids.append(item.item_id)
        used += len(block) + 2
    if not blocks:
        return Injection("", (), withheld)
    head = HEADER.format(shown=len(blocks))
    text = "\n\n".join([head, LESSON_PREAMBLE, *blocks])
    return Injection(text, tuple(ids), withheld)


def lesson_context(daemon: Daemon, run: Run, event: Mapping[str, Any], budget: int) -> str:
    """Context provider for ``hook.context``: approved lessons for an active run.

    Returns "" when the run is not active, injection is off, nothing applies, or the
    ``lesson.recalled`` record cannot be written.
    """
    if run.state is not RunState.ACTIVE or event.get("event") not in LESSON_EVENTS:
        return ""
    limits = limits_from_policy(pinned_policy_doc(daemon, run))
    injection = select(daemon, run, limits, budget)
    if not injection.lesson_ids and not injection.withheld:
        return ""
    try:
        daemon.records.append(
            "lesson.recalled",
            actor=_actor(run, event).to_dict(),
            attrs={
                "krewkal.lesson.ids": list(injection.lesson_ids)[:32],
                "krewkal.lesson.count": len(injection.lesson_ids),
                "krewkal.lesson.withheld_count": injection.withheld,
                "krewkal.lesson.source": "injection",
            },
            run_id=run.run_id,
        )
    except Exception:
        return ""
    return injection.text
