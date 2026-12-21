"""The near-miss digest: ``krewkal report`` (docs/contracts/report.md).

Reads the signed flight recorder (never the daemon, so it works when the daemon is down)
and summarises, for a period:

- runs KrewKal paused or stopped, by reason (drift, caps, policy rules, ...);
- caps hit, by cap;
- tool calls blocked, by category, and calls that waited for a person;
- what shadow rules would have blocked;
- posts withheld and secrets kept out of posts and lessons;
- lessons approved and lessons used;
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


def _alert(
    sections: dict[str, Section],
    record: dict[str, Any],
    attrs: dict[str, Any],
    flagged: dict[str, list[str]],
) -> None:
    kind = attrs.get("error.type")
    if kind == "cap_exceeded":
        cap = str(attrs.get("krewkal.cap.name", "unknown"))
        sections["caps"].item(cap, f"cap {cap}").add(record, str(record.get("run_id", "")))
        if record.get("run_id"):
            flagged.setdefault(str(record["run_id"]), []).append(str(record["record_id"]))
    elif kind == "secret_redacted":
        sections["secrets"].item("alert", "secrets redacted (alert)").add(record)


def _board(sections: dict[str, Section], record: dict[str, Any], attrs: dict[str, Any]) -> None:
    kind = record["type"]
    if kind == "post.withheld":
        reason = str(attrs.get("krewkal.scan.result") or attrs.get("error.type") or "withheld")
        sections["withheld"].item(reason, f"posts withheld ({reason})").add(record)
    if kind in ("post.created", "post.withheld", "lesson.kept") and "secret" in _families(attrs):
        what = "lessons" if kind == "lesson.kept" else "posts"
        sections["secrets"].item(what, f"secrets kept out of {what}").add(record)
    if kind == "lesson.promoted":
        sections["lessons"].item("approved", "lessons approved for later runs").add(record)
    if kind == "lesson.recalled":
        lesson = str(attrs.get("krewkal.lesson.id", ""))
        sections["lessons"].item("used", "times an approved lesson was recalled").add(
            record, lesson
        )
    if kind == "box.denied":
        rule = str(attrs.get("krewkal.box.rule") or attrs.get("krewkal.box.cause") or "box")
        sections["box"].item(rule, f"blocked by the Box sandbox ({rule})").add(record)


def _new_sections() -> dict[str, Section]:
    return {
        "runs": Section("runs", "Runs KrewKal paused or stopped", "runs"),
        "caps": Section("caps", "Caps hit", "times"),
        "blocked": Section("blocked", "Tool calls blocked", "calls"),
        "approvals": Section("approvals", "Calls that waited for a person", "calls"),
        "shadow": Section("shadow", "Calls shadow rules would have blocked", "calls"),
        "withheld": Section("withheld", "Posts withheld", "posts"),
        "secrets": Section("secrets", "Secrets kept out", "items"),
        "lessons": Section("lessons", "Lessons", "records"),
        "box": Section("box", "Sandbox blocks", "calls"),
    }


def collect(
    records: Iterable[dict[str, Any]],
    keep: Callable[[dict[str, Any]], bool],
) -> tuple[dict[str, Section], dict[str, list[str]]]:
    """Fill the sections from ``records`` that ``keep`` accepts."""
    sections = _new_sections()
    flagged: dict[str, list[str]] = {}
    for record in records:
        if not keep(record):
            continue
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
            _alert(sections, record, attrs, flagged)
        else:
            _board(sections, record, attrs)
    return sections, flagged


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
    sections, flagged = collect(kept, lambda _r: True)
    usage = cost_section(kept, flagged)
    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "generated_at": format_ts(now),
        "period": {"since": format_ts(since), "until": format_ts(until)},
        "filters": {"run_id": run_id},
        "chain": view.summary(),
        "runs_seen": sorted({str(r["run_id"]) for r in kept if r.get("type") == "run.started"}),
        "sections": [s.to_json() for s in sections.values()],
        "usage": usage,
    }
    doc["headline"] = headline(doc)
    return doc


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


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def headline(doc: dict[str, Any]) -> list[str]:  # noqa: PLR0912 - one sentence per fact
    """Plain sentences for the top of the report. Only facts with a nonzero count."""
    lines: list[str] = []
    chain = doc["chain"]
    if chain["verify"] == "fail":
        lines.append(
            "Warning: the flight recorder does not verify. "
            f"{chain['records_excluded']} records after the first failure are not counted. "
            "Run 'krewkal verify --local' for details."
        )
    blocked = int(_section(doc, "blocked")["count"])
    if blocked:
        lines.append(f"KrewKal blocked {_plural(blocked, 'tool call')}.")
    shadow = int(_section(doc, "shadow")["count"])
    if shadow:
        lines.append(
            f"Rules in shadow mode would have blocked {_plural(shadow, 'more call')}; "
            "they were allowed and recorded."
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
    withheld = _section(doc, "withheld")["count"]
    if withheld:
        lines.append(f"{_plural(withheld, 'post')} withheld from other agents.")
    secrets = _section(doc, "secrets")["count"]
    if secrets:
        lines.append(f"Secrets were kept out of {_plural(secrets, 'post or lesson')}.")
    approved = _item_count(doc, "lessons", "approved")
    used = _item_count(doc, "lessons", "used")
    if approved or used:
        lines.append(
            f"{_plural(approved, 'lesson')} approved; approved lessons were recalled "
            f"{_plural(used, 'time')}."
        )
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
            "Nothing to report for this period: no blocked calls, pauses, caps, withheld "
            "posts or recorded usage."
        )
    return lines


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
    for section in doc["sections"]:
        if not section["count"]:
            continue
        out += ["", f"{section['title']} ({section['count']})"]
        for item in section["items"]:
            detail = ", ".join(f"{k} {v}" for k, v in item["detail"].items() if k)
            extra = f" [{detail}]" if detail and section["id"] not in ("runs", "caps") else ""
            out.append(f"  {item['count']:>4}  {item['label']}{extra}")
            out.append(f"        records: {_ids(item)}")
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
    "build_report",
    "collect",
    "headline",
    "parse_since",
    "render_text",
    "rule_label",
    "summarize_counts",
]
