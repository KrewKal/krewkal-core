"""What KrewKal did for a period: ``krewkal report`` (docs/contracts/report.md).

Reads the signed flight recorder (never the daemon, so it works when the daemon is down)
and summarises, for a period, shared memory first and safety second:

- shared memory: posts shared on the board, agents that read other agents' posts, inbox
  checks, posts withheld and why, secrets kept out of posts and lessons, lessons
  proposed, approved, rejected and recalled, near-copies tracked between agents;
- safety: runs KrewKal paused or stopped, by reason; drift detections; caps hit; tool
  calls blocked, by category, and calls that waited for a person; what shadow rules
  would have blocked; Box sandbox blocks;
- token usage and estimated cost per run and per agent.

Every item carries the ids of the records it counts, so a reader can check each claim
against the chain with ``krewkal verify``. Records are content-free, so the report is too.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from krewkal.recorder.ids import format_ts
from krewkal.roi.chain import ChainView, load_chain, record_time
from krewkal.roi.prices import format_usd
from krewkal.roi.usage import cost_section

SCHEMA = "krewkal.report/1"
MAX_IDS = 20
BLOCKING = frozenset({"deny", "guide", "confirm"})
KREWKAL_PAUSE_REASONS = frozenset(
    {
        "drift_threshold",
        "cap_reached",
        "policy_rule",
        "high_severity_detection",
        "heartbeat_gap",
    }
)

#: Plain-language names for built-in rules and run state reasons.
RULE_LABELS = {
    "builtin.self_protection": "KrewKal's own files or admin commands",
    "builtin.team_inbox_write": "writing into another agent's inbox",
    "builtin.scope": "writes outside the task scope",
    "builtin.freeze": "destructive commands during a freeze",
    "builtin.egress_default": "network hosts not on the run's list",
    "builtin.privilege_escalation": "privilege escalation (sudo, chmod outside the workspace)",
    "builtin.delete_outside_workspace": "deletes outside the workspace",
    "builtin.encoding": "encoded or hidden text in posts",
    "builtin.task_file_changed": "the task file changed during a run",
    "builtin.policy_unapproved": "the policy file changed without approval",
}
REASON_LABELS = {
    "drift_threshold": "drift (agents went off task)",
    "cap_reached": "a cap was reached",
    "policy_rule": "a policy rule paused or stopped it",
    "high_severity_detection": "a high-severity detection",
    "heartbeat_gap": "KrewKal lost contact with the run",
    "kill_file": "a kill file",
    "deadline": "the deadline passed",
    "person_pause": "a person paused it",
    "person_kill": "a person stopped it",
}
STATE_WORDS = {"paused": "paused", "killed": "stopped", "expired": "expired"}
WITHHELD_LABELS = {
    "safety_check": "the safety checks",
    "judge": "the post judge",
    "author_revoked": "the author was removed from the run",
    "person": "a person",
}
#: Section id -> group. Memory leads; safety follows.
MEMORY_SECTIONS = ("board", "withheld", "secrets", "lessons")
SAFETY_SECTIONS = ("runs", "drift", "caps", "blocked", "approvals", "shadow", "box")
_DURATION = re.compile(r"^(\d{1,4})([mhdw])$")


def parse_since(text: str, now: datetime) -> datetime:
    """``7d``, ``12h``, ``30m``, ``2w`` or an ISO date or time. Raises ValueError."""
    found = _DURATION.match(text.strip())
    if found:
        amount, unit = int(found.group(1)), found.group(2)
        step = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}[unit]
        return now - timedelta(**{step: amount})
    moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def rule_label(rule_id: str) -> str:
    """Plain name of a rule id."""
    if rule_id in RULE_LABELS:
        return RULE_LABELS[rule_id]
    return f"workspace rule {rule_id}"


@dataclass
class Item:
    """One line of a section: a label, a count and the records behind it."""

    key: str
    label: str
    record_ids: list[str] = field(default_factory=list)
    detail: Counter[str] = field(default_factory=Counter)

    def add(self, record: dict[str, Any], detail: str | None = None) -> None:
        """Count ``record``."""
        self.record_ids.append(str(record["record_id"]))
        if detail:
            self.detail[detail] += 1

    def to_json(self) -> dict[str, Any]:
        """JSON form; at most :data:`MAX_IDS` record ids, the rest counted in ``more``."""
        return {
            "key": self.key,
            "label": self.label,
            "count": len(self.record_ids),
            "record_ids": self.record_ids[:MAX_IDS],
            "more": max(0, len(self.record_ids) - MAX_IDS),
            "detail": dict(sorted(self.detail.items())),
        }


class Section:
    """A titled group of items."""

    def __init__(self, section_id: str, title: str, unit: str) -> None:
        self.section_id = section_id
        self.title = title
        self.unit = unit
        self.group = "memory" if section_id in MEMORY_SECTIONS else "safety"
        self.items: dict[str, Item] = {}

    def item(self, key: str, label: str) -> Item:
        """The item for ``key``, created on first use."""
        if key not in self.items:
            self.items[key] = Item(key, label)
        return self.items[key]

    @property
    def count(self) -> int:
        """Distinct records counted (a call that matched two rules counts once)."""
        return len({r for i in self.items.values() for r in i.record_ids})

    def to_json(self) -> dict[str, Any]:
        """JSON form, items with the most records first."""
        items = sorted(self.items.values(), key=lambda i: (-len(i.record_ids), i.key))
        return {
            "id": self.section_id,
            "group": self.group,
            "title": self.title,
            "unit": self.unit,
            "count": self.count,
            "items": [i.to_json() for i in items],
        }


def _attrs(record: dict[str, Any]) -> dict[str, Any]:
    attrs = record.get("attrs")
    return attrs if isinstance(attrs, dict) else {}


def _rule_ids(attrs: dict[str, Any]) -> list[str]:
    value = attrs.get("krewkal.rule.ids")
    return [str(v) for v in value] if isinstance(value, list) else []


def _families(attrs: dict[str, Any]) -> list[str]:
    value = attrs.get("krewkal.scan.families")
    return [str(v) for v in value] if isinstance(value, list) else []


def _blocked(sections: dict[str, Section], record: dict[str, Any], attrs: dict[str, Any]) -> None:
    outcome = attrs.get("krewkal.decision.outcome")
    tool = str(attrs.get("krewkal.tool.normalized") or "other")
    rules = _rule_ids(attrs)
    if outcome in BLOCKING:
        section = sections["blocked"]
        if not rules:
            section.item(
                "run_state", "the run was paused, stopped, over a cap or past its deadline"
            ).add(record, tool)
        for rule in rules:
            section.item(rule, rule_label(rule)).add(record, tool)
        if outcome == "confirm":
            sections["approvals"].item("asked", "calls that waited for a person").add(record, tool)
    shadow = attrs.get("krewkal.decision.shadow_outcome")
    if shadow in BLOCKING and outcome not in BLOCKING:
        for rule in rules or ["unknown"]:
            sections["shadow"].item(rule, rule_label(rule)).add(record, f"{tool}:{shadow}")


def _run_state(
    sections: dict[str, Section],
    record: dict[str, Any],
    attrs: dict[str, Any],
    flagged: dict[str, list[str]],
) -> None:
    state = str(attrs.get("krewkal.run.state", ""))
    reason = str(attrs.get("krewkal.run.state_reason", ""))
    if state not in STATE_WORDS or reason in ("person_pause", "person_kill", "person_end"):
        return
    word = STATE_WORDS[state]
    label = f"{word}: {REASON_LABELS.get(reason, reason)}"
    sections["runs"].item(f"{state}.{reason}", label).add(record, str(record.get("run_id", "")))
    if state == "paused" and reason in KREWKAL_PAUSE_REASONS and record.get("run_id"):
        flagged.setdefault(str(record["run_id"]), []).append(str(record["record_id"]))


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


@dataclass
class Memory:
    """Shared-memory facts that are not one record each: distinct agents and totals."""

    authors: set[str] = field(default_factory=set)
    readers: set[str] = field(default_factory=set)
    secrets: int = 0
    lessons_handed_out: int = 0
    #: ``lessons_handed_out`` split by how: at session start, or by an agent's recall.
    lessons_injected: int = 0
    lessons_recalled: int = 0
    max_copy_depth: int = 0
    drift_on_posts: set[str] = field(default_factory=set)
    #: post and lesson ids already counted for secrets and copies, so the alert that
    #: follows a ``post.created`` or ``lesson.kept`` record is not counted again.
    secret_ids: set[str] = field(default_factory=set)
    copy_ids: set[str] = field(default_factory=set)


def _secrets(
    sections: dict[str, Section], memory: Memory, record: dict[str, Any], attrs: dict[str, Any]
) -> None:
    """A secret kept out of a post or lesson: the count on the record, else the family."""
    lesson = record["type"] == "lesson.kept"
    item_id = str(attrs.get("krewkal.lesson.id" if lesson else "krewkal.post.id", ""))
    if "krewkal.scan.secrets_redacted" in attrs:
        found = _int(attrs["krewkal.scan.secrets_redacted"])
    else:
        found = 1 if "secret" in _families(attrs) else 0
    if found <= 0:
        return
    what = "lessons" if lesson else "posts"
    sections["secrets"].item(what, f"{what} a secret was kept out of").add(record)
    memory.secrets += found
    memory.secret_ids.add(item_id)


def _copy(
    sections: dict[str, Section], memory: Memory, record: dict[str, Any], post_id: str, depth: int
) -> None:
    sections["board"].item("copies", "near-copies of another agent's post tracked").add(
        record, f"copy depth {depth}"
    )
    memory.copy_ids.add(post_id)
    memory.max_copy_depth = max(memory.max_copy_depth, depth)


def _alert(
    sections: dict[str, Section],
    memory: Memory,
    record: dict[str, Any],
    attrs: dict[str, Any],
    flagged: dict[str, list[str]],
) -> None:
    kind = attrs.get("error.type")
    post_id = str(attrs.get("krewkal.post.id", ""))
    lesson_id = str(attrs.get("krewkal.lesson.id", ""))
    if kind == "cap_exceeded":
        cap = str(attrs.get("krewkal.cap.name", "unknown"))
        sections["caps"].item(cap, f"cap {cap}").add(record, str(record.get("run_id", "")))
        if record.get("run_id"):
            flagged.setdefault(str(record["run_id"]), []).append(str(record["record_id"]))
    elif kind == "secret_redacted" and (post_id or lesson_id) not in memory.secret_ids:
        what = "lessons" if lesson_id else "posts"
        sections["secrets"].item(what, f"{what} a secret was kept out of").add(record)
        memory.secrets += 1
        memory.secret_ids.add(post_id or lesson_id)
    elif kind == "post_near_duplicate" and post_id not in memory.copy_ids:
        _copy(sections, memory, record, post_id, _int(attrs.get("krewkal.post.copy_depth")))
    elif kind == "drift_alert" or (kind == "shadow_alert" and "krewkal.drift.source" in attrs):
        source = str(attrs.get("krewkal.drift.source") or "unknown")
        mode = "enforce" if kind == "drift_alert" else "shadow"
        if source == "post":
            memory.drift_on_posts.add(str(record["record_id"]))
        for rule in _rule_ids(attrs) or ["unknown"]:
            sections["drift"].item(rule, rule_label(rule)).add(record, f"{mode} on {source}s")


def _post(
    sections: dict[str, Section], memory: Memory, record: dict[str, Any], attrs: dict[str, Any]
) -> None:
    """``post.created``, ``post.delivered``, ``post.withheld`` and ``inbox.read``."""
    kind = record["type"]
    actor = record.get("actor") or {}
    agent = str(actor.get("agent_ref", "")) if isinstance(actor, dict) else ""
    if kind == "post.created":
        sections["board"].item("shared", "posts shared on the board").add(
            record, str(attrs.get("krewkal.post.kind") or "")
        )
        if agent:
            memory.authors.add(agent)
        _secrets(sections, memory, record, attrs)
        copy_of = attrs.get("krewkal.post.copy_of")
        if copy_of:
            post_id = str(attrs.get("krewkal.post.id", ""))
            _copy(sections, memory, record, post_id, _int(attrs.get("krewkal.post.copy_depth")))
    elif kind == "post.delivered":
        withheld = attrs.get("krewkal.post.withheld")
        if withheld:
            sections["board"].item("markers", "withheld markers delivered in place of a post").add(
                record, str(withheld)
            )
            return
        sections["board"].item("delivered", "posts delivered to another agent").add(record)
        author = attrs.get("krewkal.post.author")
        if agent and agent != author and agent not in memory.readers:
            memory.readers.add(agent)
            sections["board"].item("readers", "agents that read other agents' posts").add(record)
    elif kind == "inbox.read" and attrs.get("krewkal.inbox.source") == "push":
        sections["board"].item(
            "pushes", "times KrewKal put unread posts into an agent's context"
        ).add(record, str(attrs.get("krewkal.inbox.trigger") or ""))
    elif kind == "inbox.read":
        sections["board"].item("inbox_reads", "inbox checks").add(record)
    elif kind == "post.withheld":
        reason = str(
            attrs.get("krewkal.post.withheld")
            or attrs.get("krewkal.scan.result")
            or attrs.get("error.type")
            or "withheld"
        )
        label = f"posts withheld by {WITHHELD_LABELS.get(reason, reason)}"
        sections["withheld"].item(reason, label).add(
            record, str(attrs.get("krewkal.post.stage") or "")
        )


def _lesson(
    sections: dict[str, Section], memory: Memory, record: dict[str, Any], attrs: dict[str, Any]
) -> None:
    kind = record["type"]
    lessons = sections["lessons"]
    if kind == "lesson.kept":
        lessons.item("proposed", "lessons proposed by agents").add(record)
        _secrets(sections, memory, record, attrs)
    elif kind == "lesson.promoted":
        lessons.item("approved", "lessons approved by a person for later runs").add(record)
    elif kind == "lesson.rejected":
        lessons.item("rejected", "lessons rejected by a person").add(record)
    elif kind == "lesson.recalled":
        injected = attrs.get("krewkal.lesson.source") == "injection"
        if injected:
            item = lessons.item(
                "injections", "times KrewKal handed approved lessons to a new session"
            )
        else:
            item = lessons.item("recalls", "times agents recalled approved lessons")
        ids = attrs.get("krewkal.lesson.ids")
        handed = 0
        if isinstance(ids, list):
            # One record per recall call: the ids handed out.
            item.add(record)
            for lesson_id in ids:
                item.detail[str(lesson_id)] += 1
            handed = _int(attrs.get("krewkal.lesson.count"))
        else:
            # Older chains: one record per lesson handed out.
            item.add(record, str(attrs.get("krewkal.lesson.id", "")))
            if attrs.get("krewkal.post.withheld") is None:
                handed = 1
        memory.lessons_handed_out += handed
        if injected:
            memory.lessons_injected += handed
        else:
            memory.lessons_recalled += handed


def _new_sections() -> dict[str, Section]:
    sections = [
        Section("board", "Board activity", "records"),
        Section("withheld", "Posts withheld", "posts"),
        Section("secrets", "Secrets kept out", "items"),
        Section("lessons", "Lessons", "records"),
        Section("runs", "Runs KrewKal paused or stopped", "runs"),
        Section("drift", "Drift detections", "alerts"),
        Section("caps", "Caps hit", "times"),
        Section("blocked", "Tool calls blocked", "calls"),
        Section("approvals", "Calls that waited for a person", "calls"),
        Section("shadow", "Calls shadow rules would have blocked", "calls"),
        Section("box", "Sandbox blocks", "calls"),
    ]
    return {s.section_id: s for s in sections}


def collect(
    records: Iterable[dict[str, Any]],
    keep: Callable[[dict[str, Any]], bool],
) -> tuple[dict[str, Section], dict[str, list[str]]]:
    """Fill the sections from ``records`` that ``keep`` accepts."""
    sections, flagged, _memory = collect_all(records, keep)
    return sections, flagged


class Collector:
    """Counts records one at a time, so the daemon can keep a live tally per run.

    :func:`collect_all` feeds a whole list; the run summary (``krewkal.surfaces``) feeds
    records as the daemon writes them. Both give the same sections.
    """

    def __init__(self) -> None:
        self.sections = _new_sections()
        self.memory = Memory()
        self.flagged: dict[str, list[str]] = {}

    def add(self, record: dict[str, Any]) -> None:
        """Count one record."""
        sections, memory, flagged = self.sections, self.memory, self.flagged
        attrs = _attrs(record)
        kind = record.get("type")
        if kind == "decision":
            _blocked(sections, record, attrs)
        elif kind == "approval.granted":
            sections["approvals"].item("granted", "approved by a person").add(record)
        elif kind == "approval.denied":
            sections["approvals"].item("denied", "refused by a person").add(record)
        elif kind == "run.state_changed":
            _run_state(sections, record, attrs, flagged)
        elif kind == "alert":
            _alert(sections, memory, record, attrs, flagged)
        elif kind in ("post.created", "post.delivered", "post.withheld", "inbox.read"):
            _post(sections, memory, record, attrs)
        elif isinstance(kind, str) and kind.startswith("lesson."):
            _lesson(sections, memory, record, attrs)
        elif kind == "box.denied":
            rule = str(attrs.get("krewkal.box.rule") or attrs.get("krewkal.box.cause") or "box")
            sections["box"].item(rule, f"blocked by the Box sandbox ({rule})").add(record)


def collect_all(
    records: Iterable[dict[str, Any]],
    keep: Callable[[dict[str, Any]], bool],
) -> tuple[dict[str, Section], dict[str, list[str]], Memory]:
    """:func:`collect`, plus the shared-memory totals."""
    collector = Collector()
    for record in records:
        if keep(record):
            collector.add(record)
    return collector.sections, collector.flagged, collector.memory


def _count(sections: dict[str, Section], section_id: str, key: str) -> int:
    found = sections[section_id].items.get(key)
    return len(found.record_ids) if found is not None else 0


def memory_summary(sections: dict[str, Section], memory: Memory) -> dict[str, Any]:
    """The ``memory`` object of the report: plain totals for the shared-memory section."""
    withheld = sections["withheld"]
    return {
        "posts_shared": _count(sections, "board", "shared"),
        "authors": len(memory.authors),
        "posts_delivered": _count(sections, "board", "delivered"),
        "readers": len(memory.readers),
        "inbox_reads": _count(sections, "board", "inbox_reads"),
        "board_pushes": _count(sections, "board", "pushes"),
        "withheld_markers_delivered": _count(sections, "board", "markers"),
        "posts_withheld": withheld.count,
        "withheld_by_reason": {k: len(i.record_ids) for k, i in sorted(withheld.items.items())},
        "secrets_kept_out": memory.secrets,
        "items_with_secrets": sections["secrets"].count,
        "lessons_proposed": _count(sections, "lessons", "proposed"),
        "lessons_approved": _count(sections, "lessons", "approved"),
        "lessons_rejected": _count(sections, "lessons", "rejected"),
        "lesson_recalls": _count(sections, "lessons", "recalls"),
        "lesson_injections": _count(sections, "lessons", "injections"),
        "lessons_handed_out": memory.lessons_handed_out,
        "lessons_injected": memory.lessons_injected,
        "lessons_recalled": memory.lessons_recalled,
        "copies_tracked": _count(sections, "board", "copies"),
        "max_copy_depth": memory.max_copy_depth,
        "drift_alerts_on_posts": len(memory.drift_on_posts),
    }


def build_report(  # noqa: PLR0913 - keyword-only filters
    home: Path,
    *,
    since: datetime,
    until: datetime | None = None,
    run_id: str | None = None,
    now: datetime | None = None,
    chain: ChainView | None = None,
) -> dict[str, Any]:
    """The ``krewkal.report/1`` document for records in ``[since, until)``."""
    now = now or datetime.now(UTC)
    until = until or now
    view = chain if chain is not None else load_chain(home, now=now)

    def keep(record: dict[str, Any]) -> bool:
        if run_id is not None and record.get("run_id") != run_id:
            return False
        return since <= record_time(record) < until

    kept = [r for r in view.records if keep(r)]
    sections, flagged, memory = collect_all(kept, lambda _r: True)
    usage = cost_section(kept, flagged, history=view.records)
    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "generated_at": format_ts(now),
        "period": {"since": format_ts(since), "until": format_ts(until)},
        "filters": {"run_id": run_id},
        "chain": view.summary(),
        "runs_seen": sorted({str(r["run_id"]) for r in kept if r.get("type") == "run.started"}),
        "memory": memory_summary(sections, memory),
        "sections": [s.to_json() for s in sections.values()],
        "usage": usage,
    }
    doc["runs"] = run_rollups(kept, view.records)
    doc["rollup"] = rollup(doc)
    doc["headline"] = headline(doc)
    return doc


def run_rollups(kept: list[dict[str, Any]], history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per run with records in the period, each counted from its own records only.

    A shared recorder holds every session's records; a row never counts another run's
    records, and its cost counts only what each transcript added inside this run.
    """
    by_run: dict[str, list[dict[str, Any]]] = {}
    for record in kept:
        run_id = record.get("run_id")
        if isinstance(run_id, str) and run_id:
            by_run.setdefault(run_id, []).append(record)
    rows = []
    for run_id, records in by_run.items():
        sections, flagged, memory = collect_all(records, lambda _r: True)
        mem = memory_summary(sections, memory)
        cost = cost_section(records, flagged, history=history)["total"]
        state = ""
        for record in records:
            if record.get("type") == "run.state_changed":
                state = str(_attrs(record).get("krewkal.run.state") or state)
        rows.append(
            {
                "run_id": run_id,
                "first_ts": str(records[0].get("ts", "")),
                "state": state or "active",
                "records": len(records),
                "posts_shared": mem["posts_shared"],
                "inbox_reads": mem["inbox_reads"],
                "lessons_proposed": mem["lessons_proposed"],
                "lessons_approved": mem["lessons_approved"],
                "lessons_injected": mem["lessons_injected"],
                "lessons_recalled": mem["lessons_recalled"],
                "blocked": sections["blocked"].count,
                "cost_usd_micros": int(cost["cost_usd_micros"]),
                "usage_records": len(cost["record_ids"]),
            }
        )
    rows.sort(key=lambda r: str(r["first_ts"]))
    return rows


def rollup(doc: dict[str, Any]) -> dict[str, Any]:
    """Totals for the period, for ``krewkal report --since 1d`` and the like.

    ``repeats_avoided`` stays null: a mistake an agent did not repeat leaves no record, so
    KrewKal counts what it handed out (shared posts, lessons) and not what it prevented.
    ``krewkal lookback`` shows the repeats that happened before KrewKal was installed.
    """
    mem = doc["memory"]
    total = doc["usage"]["total"]
    return {
        "runs": len(doc.get("runs", [])),
        "posts_shared": mem["posts_shared"],
        "inbox_reads": mem["inbox_reads"],
        "lessons_offered": mem["lessons_proposed"],
        "lessons_approved": mem["lessons_approved"],
        "lessons_injected": mem["lessons_injected"],
        "lessons_recalled": mem["lessons_recalled"],
        "repeats_avoided": None,
        "repeats_avoided_note": (
            "not measured: an avoided repeat leaves no record; see lessons handed out"
        ),
        "blocked": int(_section(doc, "blocked")["count"]),
        "cost_usd_micros": int(total["cost_usd_micros"]),
        "cost_basis": "estimate at Claude API list prices; not a bill",
    }


def rollup_lines(doc: dict[str, Any]) -> list[str]:
    """The period's totals and one line per run, for the text report."""
    roll = doc.get("rollup")
    if not roll or not roll["runs"]:
        return []
    out = [
        "",
        f"RUNS IN THIS PERIOD ({roll['runs']})",
        f"  Totals: {_plural(roll['posts_shared'], 'post')} shared, "
        f"{_plural(roll['inbox_reads'], 'inbox read')}, "
        f"{roll['lessons_offered']} lessons offered, {roll['lessons_approved']} approved, "
        f"{roll['lessons_injected']} injected at session start, "
        f"{_plural(roll['blocked'], 'block')}, est. {format_usd(roll['cost_usd_micros'])}.",
        "  Repeats avoided: not measured (an avoided repeat leaves no record).",
        "",
        f"  {'run':<28} {'state':<8} {'posts':>5} {'inbox':>5} {'lessons':>7} "
        f"{'blocks':>6} {'est. cost':>10}",
    ]
    for row in doc["runs"][:20]:
        lessons = row["lessons_injected"] + row["lessons_recalled"]
        out.append(
            f"  {row['run_id'][:28]:<28} {row['state'][:8]:<8} {row['posts_shared']:>5} "
            f"{row['inbox_reads']:>5} {lessons:>7} {row['blocked']:>6} "
            f"{format_usd(row['cost_usd_micros']):>10}"
        )
    if len(doc["runs"]) > 20:
        out.append(f"  ... and {len(doc['runs']) - 20} more runs (see --json)")
    out.append("  Each row counts only that run's records (lessons = handed to its agents).")
    return out


def _section(doc: dict[str, Any], section_id: str) -> dict[str, Any]:
    for section in doc["sections"]:
        if section["id"] == section_id:
            return dict(section)
    return {"count": 0, "items": []}


def _item_count(doc: dict[str, Any], section_id: str, key: str) -> int:
    for item in _section(doc, section_id)["items"]:
        if item["key"] == key:
            return int(item["count"])
    return 0


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {many or word + 's'}"


def memory_lines(doc: dict[str, Any]) -> list[str]:
    """Plain sentences about shared memory. Only facts with a nonzero count."""
    mem = doc["memory"]
    lines: list[str] = []
    if mem["posts_shared"]:
        lines.append(
            f"Agents shared {_plural(mem['posts_shared'], 'post')} on the board "
            f"({_plural(mem['authors'], 'author')})."
        )
    if mem["inbox_reads"] or mem["posts_delivered"]:
        lines.append(
            f"{_plural(mem['readers'], 'agent')} read other agents' posts: "
            f"{_plural(mem['posts_delivered'], 'post')} delivered in "
            f"{_plural(mem['inbox_reads'], 'inbox check')}"
            + (
                f" and {_plural(mem['board_pushes'], 'push', 'pushes')} into agents' context."
                if mem.get("board_pushes")
                else "."
            )
        )
    if mem["posts_withheld"]:
        why = ", ".join(
            f"{WITHHELD_LABELS.get(k, k)}: {v}" for k, v in mem["withheld_by_reason"].items()
        )
        markers = mem["withheld_markers_delivered"]
        lines.append(
            f"{_plural(mem['posts_withheld'], 'post')} withheld from other agents (by {why})"
            + (
                f"; readers got {_plural(markers, 'withheld marker')} and never the text."
                if markers
                else "."
            )
        )
    if mem["secrets_kept_out"]:
        lines.append(
            f"{_plural(mem['secrets_kept_out'], 'secret')} kept out of "
            f"{_plural(mem['items_with_secrets'], 'post or lesson', 'posts or lessons')}."
        )
    lesson_counts = (
        mem["lessons_proposed"],
        mem["lessons_approved"],
        mem["lessons_rejected"],
        mem["lesson_recalls"],
        mem.get("lesson_injections", 0),
    )
    if any(lesson_counts):
        injected = mem.get("lesson_injections", 0)
        given = (
            f"KrewKal handed lessons to {_plural(injected, 'new session')}, and agents "
            if injected
            else "and "
        )
        lines.append(
            f"Lessons: {mem['lessons_proposed']} proposed by agents, "
            f"{mem['lessons_approved']} approved and {mem['lessons_rejected']} rejected by a "
            f"person; agents recalled lessons {_plural(mem['lesson_recalls'], 'time')}"
            f"{', ' if injected else ' '}{given}"
            f"got {_plural(mem['lessons_handed_out'], 'approved lesson')}."
        )
    if mem["copies_tracked"]:
        lines.append(
            f"{_plural(mem['copies_tracked'], 'post')} near-copied another agent's post "
            f"(longest copy chain: {mem['max_copy_depth']})."
        )
    return lines


def headline(doc: dict[str, Any]) -> list[str]:
    """Plain sentences for the top of the report: shared memory first, then safety.

    Only facts with a nonzero count.
    """
    lines: list[str] = []
    chain = doc["chain"]
    if chain["verify"] == "fail":
        lines.append(
            "Warning: the flight recorder does not verify. "
            f"{chain['records_excluded']} records after the first failure are not counted. "
            "Run 'krewkal verify --local' for details."
        )
    lines += memory_lines(doc)
    blocked = int(_section(doc, "blocked")["count"])
    if blocked:
        lines.append(f"KrewKal blocked {_plural(blocked, 'tool call')}.")
    shadow = int(_section(doc, "shadow")["count"])
    if shadow:
        lines.append(
            f"Rules in shadow mode would have blocked {_plural(shadow, 'more call')}; "
            "they were allowed and recorded."
        )
    drift_alerts = int(_section(doc, "drift")["count"])
    if drift_alerts:
        on_posts = doc["memory"]["drift_alerts_on_posts"]
        lines.append(
            f"Drift rules fired {_plural(drift_alerts, 'time')} ({on_posts} on board posts)."
        )
    runs = _section(doc, "runs")
    drift = sum(i["count"] for i in runs["items"] if i["key"].endswith("drift_threshold"))
    if drift:
        lines.append(f"{_plural(drift, 'run')} paused because agents drifted off task.")
    for item in runs["items"]:
        if not item["key"].endswith("drift_threshold"):
            lines.append(f"{_plural(item['count'], 'run')} {item['label']}.")
    caps = _section(doc, "caps")["count"]
    if caps:
        lines.append(f"Caps were hit {_plural(caps, 'time')}.")
    asked = _item_count(doc, "approvals", "asked")
    if asked:
        lines.append(f"{_plural(asked, 'call')} waited for a person to approve.")
    total = doc["usage"]["total"]
    if total["record_ids"]:
        spent = format_usd(int(total["cost_usd_micros"]))
        flagged = doc["usage"]["spent_in_flagged_runs"]
        lines.append(f"Estimated spend at list prices: {spent}.")
        if flagged["runs"]:
            lines.append(
                f"{format_usd(int(flagged['cost_usd_micros']))} of it was spent in "
                f"{_plural(len(flagged['runs']), 'run')} that KrewKal later paused or that hit "
                "a cap. That is money already spent, not a saving."
            )
    if not lines:
        lines.append(
            "Nothing to report for this period: no shared posts or lessons, blocked calls, "
            "pauses, caps or recorded usage."
        )
    return lines


def _item_lines(section_id: str, item: dict[str, Any]) -> list[str]:
    detail = ", ".join(f"{k}: {v}" for k, v in item["detail"].items() if k)
    extra = f" [{detail}]" if detail and section_id not in ("runs", "caps") else ""
    return [f"  {item['count']:>4}  {item['label']}{extra}", f"        records: {_ids(item)}"]


def _ids(item: dict[str, Any]) -> str:
    shown = item["record_ids"][:3]
    rest = item["count"] - len(shown)
    return ", ".join(shown) + (f", +{rest} more" if rest > 0 else "")


def render_text(doc: dict[str, Any]) -> str:
    """Human output for ``krewkal report``. ASCII only."""
    period = doc["period"]
    chain = doc["chain"]
    out = [
        f"KrewKal report, {period['since']} to {period['until']}",
        f"Recorder: {chain['verify']}, {chain['records_read']} records read"
        + (f", {chain['records_unsigned']} not yet signed" if chain["records_unsigned"] else "")
        + (f", {chain['records_excluded']} not counted" if chain["records_excluded"] else ""),
        "",
    ]
    out += [f"  {line}" for line in doc["headline"]]
    out += rollup_lines(doc)
    for group, title in (("memory", "SHARED MEMORY"), ("safety", "SAFETY")):
        shown = [s for s in doc["sections"] if s.get("group") == group and s["count"]]
        if not shown:
            continue
        out += ["", title]
        for section in shown:
            # Memory sections mix record kinds, so their total is not shown.
            count = f" ({section['count']})" if group == "safety" else ""
            out += ["", f"{section['title']}{count}"]
            for item in section["items"]:
                out += _item_lines(section["id"], item)
    usage = doc["usage"]
    if usage["total"]["record_ids"]:
        out += ["", "Spend by run (estimate at Claude API list prices; not a bill)"]
        for run in usage["runs"][:10]:
            name = run["run_id"] or "outside any run"
            tokens = run["input_tokens"] + run["output_tokens"]
            tokens += run["cache_read_tokens"] + run["cache_write_tokens"]
            out.append(f"  {format_usd(run['cost_usd_micros']):>10}  {name}  ({tokens:,} tokens)")
        out += ["", "Spend by agent"]
        for agent in usage["agents"][:10]:
            name = agent["run_id"] or "outside any run"
            out.append(f"  {format_usd(agent['cost_usd_micros']):>10}  {agent['agent']} in {name}")
        unpriced = usage["total"]["unpriced_models"]
        if unpriced:
            out.append("  No list price for: " + ", ".join(unpriced) + " (tokens counted, cost 0)")
    out += ["", "Check any record id against the signed chain with 'krewkal verify --local'."]
    return "\n".join(out)


def summarize_counts(doc: dict[str, Any]) -> dict[str, int]:
    """Section id -> count, for tests and the console."""
    return {s["id"]: int(s["count"]) for s in doc["sections"]}


__all__ = [
    "SCHEMA",
    "Collector",
    "build_report",
    "collect",
    "collect_all",
    "headline",
    "memory_lines",
    "memory_summary",
    "parse_since",
    "render_text",
    "rollup",
    "rule_label",
    "run_rollups",
    "summarize_counts",
]
