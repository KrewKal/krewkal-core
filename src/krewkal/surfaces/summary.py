"""The end-of-run summary (docs/contracts/surfaces.md section 2).

One short block per run: what the agents shared and learned first, then what was blocked
or waited for a person, then the estimated cost. It is built with the same counting code
as ``krewkal report`` (:class:`krewkal.roi.report.Collector`), fed one record at a time,
so every number is a count of records and each count keeps the ids of its records.

The daemon keeps one :class:`RunTally` per live run and finishes it when the run ends,
is killed, passes its deadline or is paused at a cap (a cap pause cannot be resumed).
``krewkal report --run <id> --summary`` rebuilds the same tally from the signed chain.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from krewkal.recorder.ids import parse_ts
from krewkal.roi.prices import format_usd
from krewkal.roi.report import Collector, memory_summary
from krewkal.roi.usage import UsageLedger, cost_section, usage_key

SCHEMA = "krewkal.run_summary/1"
MAX_IDS = 20
TERMINAL_STATES = frozenset({"ended", "killed", "expired"})
STATE_WORDS = {
    "ended": "ended",
    "killed": "stopped",
    "expired": "deadline reached",
    "paused": "paused",
    "active": "running",
}
REASON_WORDS = {
    "person_end": "by you",
    "person_kill": "by you",
    "kill_file": "by a kill file",
    "deadline": "",
    "cap_reached": "at a cap",
    "drift_threshold": "for drift",
    "policy_rule": "by a policy rule",
    "high_severity_detection": "by a high-severity detection",
    "heartbeat_gap": "after KrewKal lost contact",
    "person_pause": "by you",
    "idle": "when its agents went idle",
}


def needs_summary(state: str, reason: str) -> bool:
    """True when a run in ``state`` for ``reason`` is over for good.

    Ended, killed and expired runs never change again. A run paused at a cap cannot be
    resumed either (run.md section 3), so it is summarised then.
    """
    return state in TERMINAL_STATES or (state == "paused" and reason == "cap_reached")


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {many or word + 's'}"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


@dataclass
class RunTally:
    """Live counts for one run, from the records written for it."""

    run_id: str
    collector: Collector = field(default_factory=Collector)
    usage: list[dict[str, Any]] = field(default_factory=list)
    records: int = 0
    started_at: str | None = None
    ended_at: str | None = None
    state: str = "active"
    reason: str = "started"
    agents: set[str] = field(default_factory=set)
    lessons_kept: dict[str, str] = field(default_factory=dict)
    #: approval id -> time it was requested; granted or refused ones are removed. Used
    #: by the status line only: an open approval stops mattering when the run ends.
    approvals_open: dict[str, str] = field(default_factory=dict)
    #: (transcript, model, tier) -> the usage record that transcript had before this run
    #: first reported it, so the run counts only what the transcript added in the run.
    usage_prior: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)

    def note_prior(self, record: dict[str, Any], prior: dict[str, Any] | None) -> None:
        """Keep ``prior`` as the baseline of ``record``'s transcript, at first sight only."""
        key = usage_key(record)
        if prior is None or prior.get("run_id") == self.run_id or key in self.usage_prior:
            return
        if any(usage_key(r) == key for r in self.usage):
            return
        self.usage_prior[key] = prior

    def add(self, record: dict[str, Any]) -> None:
        """Count one record of this run."""
        kind = str(record.get("type", ""))
        if kind == "run.summarized":
            return
        self.records += 1
        attrs = _dict(record.get("attrs"))
        actor = _dict(record.get("actor"))
        ts = str(record.get("ts") or "")
        if kind == "run.started" and ts:
            self.started_at = ts
        elif kind == "run.state_changed":
            self.state = str(attrs.get("krewkal.run.state", self.state))
            self.reason = str(attrs.get("krewkal.run.state_reason", self.reason))
            if needs_summary(self.state, self.reason) and ts:
                self.ended_at = ts
        elif kind == "usage.recorded":
            self.usage.append(record)
        elif kind == "lesson.kept":
            lesson_id = attrs.get("krewkal.lesson.id")
            if isinstance(lesson_id, str):
                self.lessons_kept[lesson_id] = str(record.get("record_id", ""))
        elif kind == "approval.requested":
            approval_id = attrs.get("krewkal.approval.id")
            if isinstance(approval_id, str):
                self.approvals_open[approval_id] = ts
        elif kind in ("approval.granted", "approval.denied"):
            self.approvals_open.pop(str(attrs.get("krewkal.approval.id", "")), None)
        agent = actor.get("agent_ref")
        if actor.get("kind") == "agent" and isinstance(agent, str) and agent:
            self.agents.add(agent)
        self.collector.add(record)

    # -- derived counts ----------------------------------------------------------------

    def lessons_waiting(self, resolved: set[str]) -> list[str]:
        """Lessons agents kept in this run that no person has approved or rejected."""
        return [i for i in self.lessons_kept if i not in resolved]

    def blocked(self) -> int:
        """Distinct tool calls blocked in this run."""
        return self.collector.sections["blocked"].count

    def posts(self) -> int:
        """Posts shared on the board in this run."""
        item = self.collector.sections["board"].items.get("shared")
        return len(item.record_ids) if item is not None else 0


def _count(tally: RunTally, section: str, key: str) -> int:
    item = tally.collector.sections[section].items.get(key)
    return len(item.record_ids) if item is not None else 0


def _duration_s(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    try:
        return max(0, int((parse_ts(end) - parse_ts(start)).total_seconds()))
    except ValueError:
        return None


def summary_doc(
    tally: RunTally, resolved: set[str], *, now_ts: str | None = None
) -> dict[str, Any]:
    """The ``krewkal.run_summary/1`` document. Integers and short labels only."""
    sections = tally.collector.sections
    memory = memory_summary(sections, tally.collector.memory)
    waiting = tally.lessons_waiting(resolved)
    usage = cost_section(
        tally.usage,
        tally.collector.flagged,
        history=[*tally.usage_prior.values(), *tally.usage],
    )
    total = usage["total"]
    blocked_by_rule = {
        key: len(item.record_ids) for key, item in sorted(sections["blocked"].items.items())
    }
    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "run_id": tally.run_id,
        "state": tally.state,
        "state_reason": tally.reason,
        "started_at": tally.started_at,
        "ended_at": tally.ended_at,
        "duration_s": _duration_s(tally.started_at, tally.ended_at or now_ts),
        "agents": len(tally.agents),
        "memory": memory,
        "lessons_waiting": len(waiting),
        "lessons_waiting_ids": waiting[:MAX_IDS],
        "blocked": tally.blocked(),
        "blocked_by_rule": blocked_by_rule,
        "shadow": sections["shadow"].count,
        "asked": _count(tally, "approvals", "asked"),
        "approved": _count(tally, "approvals", "granted"),
        "refused": _count(tally, "approvals", "denied"),
        "drift_alerts": sections["drift"].count,
        "caps_hit": sections["caps"].count,
        "box_blocked": sections["box"].count,
        "cost": {
            "cost_usd_micros": int(total["cost_usd_micros"]),
            "usage_records": len(total["record_ids"]),
            "unpriced_models": list(total.get("unpriced_models", [])),
            "basis": "estimate at Claude API list prices; not a bill",
        },
        "records": tally.records,
        "sections": [s.to_json() for s in sections.values() if s.count],
    }
    doc["headline"] = headline(doc)
    return doc


def headline(doc: dict[str, Any]) -> str:
    """One sentence: shared memory first, then what waits for a person, blocks, cost."""
    mem = doc["memory"]
    parts: list[str] = []
    if mem["posts_shared"]:
        parts.append(
            f"{_plural(mem['posts_shared'], 'post')} shared by {_plural(mem['authors'], 'agent')}"
        )
    if mem["lessons_handed_out"]:
        parts.append(lessons_given_text(mem))
    if doc["lessons_waiting"]:
        parts.append(f"{_plural(doc['lessons_waiting'], 'lesson')} waiting for your approval")
    if doc["blocked"]:
        parts.append(f"{_plural(doc['blocked'], 'tool call')} blocked")
    if doc["cost"]["usage_records"]:
        parts.append(f"est. {format_usd(doc['cost']['cost_usd_micros'])}")
    if not parts:
        return "This run: nothing to report."
    return "This run: " + ", ".join(parts) + "."


def _duration_text(seconds: int | None) -> str:
    if seconds is None:
        return ""
    if seconds < 60:
        return f"{seconds} s"
    minutes = seconds // 60
    if minutes < 120:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


def _state_text(doc: dict[str, Any]) -> str:
    word = STATE_WORDS.get(doc["state"], doc["state"])
    why = REASON_WORDS.get(doc["state_reason"], doc["state_reason"])
    return f"{word} {why}".strip()


def lessons_given_text(mem: dict[str, Any]) -> str:
    """Approved lessons handed to agents, said by how: at session start or by recall."""
    total = int(mem["lessons_handed_out"])
    injected = int(mem.get("lessons_injected", 0))
    recalled = int(mem.get("lessons_recalled", total - injected))
    if injected and recalled:
        return (
            f"{_plural(total, 'approved lesson')} handed to agents "
            f"({injected} at session start, {recalled} by recall)"
        )
    if injected:
        return f"{_plural(total, 'approved lesson')} handed to agents at session start"
    return f"{_plural(total, 'approved lesson')} recalled"


def _shared_line(mem: dict[str, Any]) -> str:
    if not (
        mem["posts_shared"]
        or mem["inbox_reads"]
        or mem["lesson_recalls"]
        or mem["lessons_handed_out"]
    ):
        return "nothing posted on the board"
    parts = [f"{_plural(mem['posts_shared'], 'post')} by {_plural(mem['authors'], 'agent')}"]
    if mem["posts_delivered"] or mem["inbox_reads"]:
        parts.append(
            f"{mem['posts_delivered']} delivered to other agents in "
            f"{_plural(mem['inbox_reads'], 'inbox check')}"
        )
    if mem["lessons_handed_out"]:
        parts.append(lessons_given_text(mem))
    return "; ".join(parts)


def _blocked_line(doc: dict[str, Any]) -> str:
    ranked = sorted(doc["blocked_by_rule"].items(), key=lambda kv: (-kv[1], kv[0]))
    shown = [f"{'run state' if key == 'run_state' else key}: {n}" for key, n in ranked[:4]]
    if len(ranked) > 4:
        shown.append(f"{len(ranked) - 4} more rules")
    return f"{_plural(doc['blocked'], 'tool call')} ({', '.join(shown)})"


def render_summary(doc: dict[str, Any]) -> str:
    """Human text for the summary. ASCII only; only lines with something to say."""
    mem = doc["memory"]
    bits = [b for b in (_duration_text(doc["duration_s"]), _plural(doc["agents"], "agent")) if b]
    out = [f"KrewKal, run {doc['run_id']} ({', '.join(bits)}; {_state_text(doc)})"]
    out.append(f"  {doc['headline']}")
    rows: list[tuple[str, str]] = [("Shared", _shared_line(mem))]
    lesson_counts = (mem["lessons_proposed"], mem["lessons_approved"], mem["lessons_rejected"])
    if any(lesson_counts):
        rows.append(
            (
                "Lessons",
                f"{mem['lessons_proposed']} proposed, {mem['lessons_approved']} approved, "
                f"{mem['lessons_rejected']} rejected",
            )
        )
    if doc["lessons_waiting"]:
        rows.append(
            (
                "Waiting",
                f"{_plural(doc['lessons_waiting'], 'lesson')} for your approval  ->  "
                "krewkal board --lessons",
            )
        )
    if mem["posts_withheld"]:
        rows.append(
            ("Withheld", f"{_plural(mem['posts_withheld'], 'post')} kept from other agents")
        )
    if mem["secrets_kept_out"]:
        rows.append(
            ("Secrets", f"{_plural(mem['secrets_kept_out'], 'secret')} kept out of the board")
        )
    if doc["blocked"]:
        rows.append(("Blocked", _blocked_line(doc)))
    if doc["shadow"]:
        rows.append(
            ("Shadow", f"{_plural(doc['shadow'], 'call')} matched rules in shadow mode and ran")
        )
    if doc["asked"] or doc["approved"] or doc["refused"]:
        rows.append(
            (
                "Asked",
                f"{_plural(doc['asked'], 'call')} waited for you: {doc['approved']} approved, "
                f"{doc['refused']} refused",
            )
        )
    if doc["drift_alerts"]:
        rows.append(("Drift", f"{_plural(doc['drift_alerts'], 'drift alert')}"))
    if doc["caps_hit"]:
        rows.append(("Caps", f"hit {_plural(doc['caps_hit'], 'time')}"))
    if doc["box_blocked"]:
        rows.append(("Box", f"{_plural(doc['box_blocked'], 'call')} blocked by the sandbox"))
    if doc["cost"]["usage_records"]:
        rows.append(
            (
                "Cost",
                f"est. {format_usd(doc['cost']['cost_usd_micros'])} at list prices "
                "(Claude Code usage only; not a bill)",
            )
        )
    rows.append(
        (
            "Record",
            f"{_plural(doc['records'], 'record')}  ->  krewkal report --run {doc['run_id']}",
        )
    )
    out += [f"  {label + ':':<10}{text}" for label, text in rows]
    return "\n".join(out)


def tally_from_records(records: Iterable[dict[str, Any]], run_id: str) -> tuple[RunTally, set[str]]:
    """A tally for ``run_id`` and every lesson id a person has approved or rejected."""
    tally = RunTally(run_id)
    resolved: set[str] = set()
    ledger = UsageLedger()
    for record in records:
        kind = record.get("type")
        prior = ledger.observe(record)
        if kind == "usage.recorded" and record.get("run_id") == run_id:
            tally.note_prior(record, prior)
        if kind in ("lesson.promoted", "lesson.rejected"):
            lesson_id = _dict(record.get("attrs")).get("krewkal.lesson.id")
            if isinstance(lesson_id, str):
                resolved.add(lesson_id)
        if record.get("run_id") == run_id:
            tally.add(record)
    return tally, resolved


def summarized_attrs(doc: dict[str, Any]) -> dict[str, Any]:
    """Content-free attributes of the ``run.summarized`` record: counts only."""
    mem = doc["memory"]
    return {
        "krewkal.summary.records": int(doc["records"]),
        "krewkal.summary.agents": int(doc["agents"]),
        "krewkal.summary.posts": int(mem["posts_shared"]),
        "krewkal.summary.inbox_reads": int(mem["inbox_reads"]),
        "krewkal.summary.lessons_proposed": int(mem["lessons_proposed"]),
        "krewkal.summary.lessons_waiting": int(doc["lessons_waiting"]),
        "krewkal.summary.lessons_recalled": int(mem.get("lessons_recalled", 0)),
        "krewkal.summary.lessons_injected": int(mem.get("lessons_injected", 0)),
        "krewkal.summary.withheld": int(mem["posts_withheld"]),
        "krewkal.summary.blocked": int(doc["blocked"]),
        "krewkal.summary.shadow": int(doc["shadow"]),
        "krewkal.summary.asked": int(doc["asked"]),
        "krewkal.summary.cost_usd_micros": int(doc["cost"]["cost_usd_micros"]),
        "krewkal.run.state": str(doc["state"]),
        "krewkal.run.state_reason": str(doc["state_reason"]),
    }


__all__ = [
    "SCHEMA",
    "RunTally",
    "headline",
    "needs_summary",
    "render_summary",
    "summarized_attrs",
    "summary_doc",
    "tally_from_records",
]
