"""Run cost from ``usage.recorded`` records (report.md section 4).

Each ``usage.recorded`` record holds cumulative totals for one transcript and one
(model, tier). The latest record for a (transcript, model, tier) replaces earlier ones, so
reporting the same transcript at every ``Stop`` never counts it twice.

Totals are grouped per run and per agent (tool, session and the tool's agent id). Usage
reported from a session that was not in a run is kept under ``run_id: null``.

A transcript's totals are cumulative over the whole session, and one session can span
several runs (or start before a run and join it). So a run, or a report period, counts
only what the transcript added while it was in scope: each record counts the increase
since the previous record of the same (transcript, model, tier), wherever that record
was. Without this, a long session's earlier spend was counted again in every run it
joined (field report, 2026-12-23, issue 10).

The report states what was spent. It never states a saving: what a stopped run would
have gone on to cost is not known.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

TOKEN_FIELDS = (
    ("input_tokens", "gen_ai.usage.input_tokens"),
    ("output_tokens", "gen_ai.usage.output_tokens"),
    ("cache_read_tokens", "krewkal.usage.cache_read_tokens"),
    ("cache_write_tokens", "krewkal.usage.cache_write_tokens"),
)


@dataclass
class Totals:
    """Token and cost totals."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    usd_micros: int = 0
    unpriced_models: set[str] = field(default_factory=set)
    record_ids: list[str] = field(default_factory=list)

    def add(self, attrs: dict[str, Any], record_id: str) -> None:
        """Add one ``usage.recorded`` record."""
        for name, key in TOKEN_FIELDS:
            value = attrs.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                setattr(self, name, getattr(self, name) + value)
        cost = attrs.get("krewkal.cost.usd_micros")
        if isinstance(cost, int) and not isinstance(cost, bool):
            self.usd_micros += cost
        else:
            self.unpriced_models.add(str(attrs.get("gen_ai.request.model", "unknown")))
        self.record_ids.append(record_id)

    def to_json(self) -> dict[str, Any]:
        """JSON form."""
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "cost_usd_micros": self.usd_micros,
            "unpriced_models": sorted(self.unpriced_models),
            "record_ids": self.record_ids,
        }


#: Cumulative attributes of a ``usage.recorded`` record, scoped by :func:`scope_usage`.
CUMULATIVE = (
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "krewkal.usage.cache_read_tokens",
    "krewkal.usage.cache_write_tokens",
    "krewkal.usage.cache_write_1h_tokens",
    "krewkal.usage.message_count",
)
COST = "krewkal.cost.usd_micros"
UsageKey = tuple[str, str, str]


def _n(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def usage_key(record: dict[str, Any]) -> UsageKey:
    """(transcript, model, tier) of a ``usage.recorded`` record."""
    attrs = record.get("attrs", {})
    return (
        str(attrs.get("krewkal.transcript.path_sha256", record.get("record_id", ""))),
        str(attrs.get("gen_ai.request.model", "")),
        str(attrs.get("krewkal.usage.tier", "base")),
    )


class UsageLedger:
    """The last ``usage.recorded`` record seen per (transcript, model, tier).

    The daemon's summary watcher feeds it every record, so a run's tally can keep the
    value a transcript had before the run first saw it (its baseline).
    """

    def __init__(self) -> None:
        self.last: dict[UsageKey, dict[str, Any]] = {}

    def observe(self, record: dict[str, Any]) -> dict[str, Any] | None:
        """The previous record of the same key (None at first sight); remembers this one."""
        if record.get("type") != "usage.recorded":
            return None
        key = usage_key(record)
        prior = self.last.get(key)
        self.last[key] = record
        return prior


def scope_usage(
    history: Iterable[dict[str, Any]], kept: set[str] | None = None
) -> list[dict[str, Any]]:
    """``usage.recorded`` records rewritten to count only what each scope added.

    ``history`` is in chain order and may include records outside the report (they set
    the baseline). Records whose id is in ``kept`` (all, when ``kept`` is None) are
    returned, with cumulative attributes replaced by the running total of increases
    inside their scope, the record's run (``None`` outside any run). A value lower than
    the one before means the transcript started again, so it counts in full.
    """
    last: dict[UsageKey, dict[str, Any]] = {}
    totals: dict[tuple[str, UsageKey], dict[str, int]] = {}
    out: list[dict[str, Any]] = []
    for record in history:
        if record.get("type") != "usage.recorded":
            continue
        attrs = record.get("attrs", {})
        key = usage_key(record)
        prev = last.get(key, {})
        last[key] = attrs
        if kept is not None and str(record.get("record_id")) not in kept:
            continue
        reset = any(_n(attrs.get(f)) < _n(prev.get(f)) for f in CUMULATIVE)
        acc = totals.setdefault((str(record.get("run_id") or ""), key), {})
        scoped = dict(attrs)
        for name in (*CUMULATIVE, COST):
            value = attrs.get(name)
            if name == COST and not (isinstance(value, int) and not isinstance(value, bool)):
                continue  # unpriced: Totals reports the model
            step = _n(value) if reset else max(0, _n(value) - _n(prev.get(name)))
            acc[name] = acc.get(name, 0) + step
            scoped[name] = acc[name]
        out.append({**record, "attrs": scoped})
    return out


def latest_usage(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The latest ``usage.recorded`` record per (run, transcript, model, tier), in chain order.

    Give it records from :func:`scope_usage`, whose totals are already per run.
    """
    latest: dict[tuple[str, UsageKey], dict[str, Any]] = {}
    for record in records:
        if record.get("type") != "usage.recorded":
            continue
        latest[(str(record.get("run_id") or ""), usage_key(record))] = record
    return sorted(latest.values(), key=lambda r: int(r["seq"]))


def agent_label(record: dict[str, Any]) -> str:
    """``<tool>/<agent id>`` for a usage record; the main agent is ``main``."""
    actor = record.get("actor", {})
    attrs = record.get("attrs", {})
    tool = str(actor.get("tool") or "")
    if not tool and attrs.get("krewkal.usage.source") == "claude_code_transcript":
        tool = "claude_code"
    return f"{tool or 'unknown'}/{attrs.get('gen_ai.agent.id', 'unknown')}"


def cost_section(
    records: list[dict[str, Any]],
    flagged_runs: dict[str, list[str]],
    *,
    history: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The ``usage`` object of a report.

    ``flagged_runs`` maps run ids that KrewKal later paused or that hit a cap to the record
    ids that show it. ``history`` is every earlier record in chain order (or at least
    the earlier ``usage.recorded`` records of the same transcripts); it sets each
    transcript's baseline, so ``records`` count only what they added.
    """
    total = Totals()
    runs: dict[str, Totals] = {}
    agents: dict[tuple[str, str], Totals] = {}
    tables: set[str] = set()
    if history is None:
        scoped = scope_usage(records)
    else:
        kept = {str(r.get("record_id")) for r in records if r.get("type") == "usage.recorded"}
        scoped = scope_usage(history, kept)
    for record in latest_usage(scoped):
        attrs = record.get("attrs", {})
        run_key = str(record.get("run_id") or "")
        total.add(attrs, record["record_id"])
        runs.setdefault(run_key, Totals()).add(attrs, record["record_id"])
        agents.setdefault((run_key, agent_label(record)), Totals()).add(attrs, record["record_id"])
        table = attrs.get("krewkal.cost.price_table")
        if isinstance(table, str):
            tables.add(table)
    flagged = Totals()
    for run_id, totals in runs.items():
        if run_id and run_id in flagged_runs:
            flagged.usd_micros += totals.usd_micros
            flagged.input_tokens += totals.input_tokens
            flagged.output_tokens += totals.output_tokens
            flagged.cache_read_tokens += totals.cache_read_tokens
            flagged.cache_write_tokens += totals.cache_write_tokens
            flagged.record_ids.extend(flagged_runs[run_id])
    return {
        "price_tables": sorted(tables),
        "basis": "estimate at Claude API list prices; not a bill",
        "total": total.to_json(),
        "runs": [
            {"run_id": run_id or None, **totals.to_json()}
            for run_id, totals in sorted(runs.items(), key=lambda kv: -kv[1].usd_micros)
        ],
        "agents": [
            {"run_id": run_id or None, "agent": agent, **totals.to_json()}
            for (run_id, agent), totals in sorted(agents.items(), key=lambda kv: -kv[1].usd_micros)
        ],
        "spent_in_flagged_runs": {
            "runs": sorted(r for r in flagged_runs if r in runs),
            **flagged.to_json(),
        },
    }
