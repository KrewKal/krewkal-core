"""Run cost from ``usage.recorded`` records (report.md section 4).

Each ``usage.recorded`` record holds cumulative totals for one transcript and one
(model, tier). The latest record for a (transcript, model, tier) replaces earlier ones, so
reporting the same transcript at every ``Stop`` never counts it twice.

Totals are grouped per run and per agent (tool, session and the tool's agent id). Usage
reported from a session that was not in a run is kept under ``run_id: null``.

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


def latest_usage(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The latest ``usage.recorded`` record per (transcript, model, tier), in chain order."""
    latest: dict[tuple[str, str, str], dict[str, Any]] = {}
    for record in records:
        if record.get("type") != "usage.recorded":
            continue
        attrs = record.get("attrs", {})
        key = (
            str(attrs.get("krewkal.transcript.path_sha256", record["record_id"])),
            str(attrs.get("gen_ai.request.model", "")),
            str(attrs.get("krewkal.usage.tier", "base")),
        )
        latest[key] = record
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
    records: list[dict[str, Any]], flagged_runs: dict[str, list[str]]
) -> dict[str, Any]:
    """The ``usage`` object of a report.

    ``flagged_runs`` maps run ids that KrewKal later paused or that hit a cap to the record
    ids that show it.
    """
    total = Totals()
    runs: dict[str, Totals] = {}
    agents: dict[tuple[str, str], Totals] = {}
    tables: set[str] = set()
    for record in latest_usage(records):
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
