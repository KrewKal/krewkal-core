"""``krewkal trial``: every rule in shadow for N days, then a report and one-command enforce.

Contract: docs/contracts/report.md section 5. During a trial, for one workspace:

- every rule in the approved policy is evaluated in shadow mode: it is recorded as
  ``krewkal.decision.shadow_outcome`` and the call proceeds;
- every built-in rule that has a mode (``builtin_modes``) is shadow too;
- what does **not** change: the always-enforced built-ins (self-protection, team inbox),
  run state, deadlines, caps and kill files. A trial weakens rules, never the stop button;
- tool calls in the workspace are evaluated even when no run is active, so the trial sees
  the person's real work, not only work done inside runs;
- each decision made under a trial carries ``krewkal.trial.id``.

Starting a trial lowers protection, so it needs presence (as a policy change). Ending a
trial early raises protection and does not. ``krewkal trial enforce`` edits the policy
file, then applies it through ``policy.apply``, which needs presence.

This module has no daemon imports: storage goes through a small ``MetaStore`` protocol.
"""

from __future__ import annotations

import copy
import json
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from krewkal.recorder.ids import format_ts, parse_ts

DEFAULT_DAYS = 7
MAX_DAYS = 30
INDEX_KEY = "trial:index"
SHADOWABLE_BUILTINS = (
    "builtin.scope",
    "builtin.freeze",
    "builtin.egress_default",
    "builtin.privilege_escalation",
    "builtin.delete_outside_workspace",
    "builtin.encoding",
)


class MetaStore(Protocol):
    """The two store methods a trial needs."""

    def meta_get(self, key: str) -> str | None:
        """Read a value."""

    def meta_set(self, key: str, value: str) -> None:
        """Write a value."""


@dataclass(frozen=True)
class Trial:
    """One trial for one workspace."""

    trial_id: str
    workspace_root: str
    root_sha256: str
    started_at: str
    ends_at: str
    days: int
    policy_sha256: str
    policy_version: int
    state: str = "active"
    ended_at: str | None = None
    end_reason: str | None = None

    def active(self, now: datetime) -> bool:
        """True while the trial is running."""
        return self.state == "active" and now < parse_ts(self.ends_at)

    def covers(self, path: str) -> bool:
        """True when ``path`` is the workspace or inside it."""
        real = os.path.realpath(path)
        root = self.workspace_root.rstrip("/")
        return real == root or real.startswith(root + "/")

    def to_json(self) -> dict[str, Any]:
        """JSON form for the local API."""
        return asdict(self)


def _key(root_sha256: str) -> str:
    return f"trial:{root_sha256}"


def _index(store: MetaStore) -> list[str]:
    raw = store.meta_get(INDEX_KEY)
    try:
        value = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def save(store: MetaStore, trial: Trial) -> None:
    """Store ``trial`` and add it to the index."""
    store.meta_set(_key(trial.root_sha256), json.dumps(trial.to_json(), sort_keys=True))
    index = _index(store)
    if trial.root_sha256 not in index:
        store.meta_set(INDEX_KEY, json.dumps([*index, trial.root_sha256]))


def load(store: MetaStore, root_sha256: str) -> Trial | None:
    """The latest trial for a workspace, or None."""
    raw = store.meta_get(_key(root_sha256))
    if not raw:
        return None
    try:
        return Trial(**json.loads(raw))
    except (TypeError, ValueError):
        return None


def all_trials(store: MetaStore) -> list[Trial]:
    """Every stored trial (active or not)."""
    found = (load(store, sha) for sha in _index(store))
    return [t for t in found if t is not None]


def covering(trials: Iterable[Trial], path: str, now: datetime) -> Trial | None:
    """The active trial whose workspace contains ``path``; the innermost wins."""
    hits = [t for t in trials if t.active(now) and t.covers(path)]
    return max(hits, key=lambda t: len(t.workspace_root)) if hits else None


def expired(trials: Iterable[Trial], now: datetime) -> list[Trial]:
    """Trials still marked active whose end time has passed."""
    return [t for t in trials if t.state == "active" and now >= parse_ts(t.ends_at)]


def new_trial(  # noqa: PLR0913 - the facts the presence prompt and record show
    *,
    trial_id: str,
    workspace_root: str,
    root_sha256: str,
    now: datetime,
    days: int,
    policy_sha256: str,
    policy_version: int,
) -> Trial:
    """A new active trial. Raises ValueError for a bad ``days``."""
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"days must be 1 to {MAX_DAYS}")
    return Trial(
        trial_id=trial_id,
        workspace_root=workspace_root,
        root_sha256=root_sha256,
        started_at=format_ts(now),
        ends_at=format_ts(now + timedelta(days=days)),
        days=days,
        policy_sha256=policy_sha256,
        policy_version=policy_version,
    )


def ended(trial: Trial, now: datetime, reason: str) -> Trial:
    """``trial`` marked ended."""
    data = trial.to_json()
    data.update(state="ended", ended_at=format_ts(now), end_reason=reason)
    return Trial(**data)


def shadow_doc(doc: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A copy of a policy document with every rule and mode-able built-in in shadow."""
    if doc is None:
        return None
    out = copy.deepcopy(dict(doc))
    out["rules"] = [{**rule, "mode": "shadow"} for rule in out.get("rules", [])]
    out["builtin_modes"] = dict.fromkeys(SHADOWABLE_BUILTINS, "shadow")
    return out


# -- trial report ----------------------------------------------------------------------


def trial_report(
    records: Iterable[dict[str, Any]], trial: Trial, policy_doc: Mapping[str, Any] | None
) -> dict[str, Any]:
    """What KrewKal would have blocked or paused during ``trial``, per rule.

    Reads decision records that carry this trial's id. For each rule: how many calls it
    would have blocked, by outcome and tool, the record ids, and the rule's mode in the
    approved policy, so a person can pick which to enforce.
    """
    policy_rules = list((policy_doc or {}).get("rules", []))
    modes = {str(r["id"]): str(r.get("mode", "shadow")) for r in policy_rules}
    kinds = {str(r["id"]): str(r.get("kind", "")) for r in policy_rules}
    actions = {str(r["id"]): str(r.get("action", "")) for r in policy_rules}
    rules: dict[str, dict[str, Any]] = {}
    decisions = 0
    calls_with_hits: set[str] = set()
    for record in records:
        attrs = record.get("attrs") or {}
        if record.get("type") != "decision" or attrs.get("krewkal.trial.id") != trial.trial_id:
            continue
        decisions += 1
        shadow = attrs.get("krewkal.decision.shadow_outcome")
        if shadow not in ("deny", "guide", "confirm"):
            continue
        rule_ids = attrs.get("krewkal.rule.ids")
        for rule in rule_ids if isinstance(rule_ids, list) else []:
            if str(rule) not in modes:
                continue
            entry = rules.setdefault(
                str(rule),
                {
                    "rule_id": str(rule),
                    "kind": kinds.get(str(rule), ""),
                    "action": actions.get(str(rule), ""),
                    "mode_before_trial": modes.get(str(rule), "shadow"),
                    "count": 0,
                    "tools": {},
                    "runs": set(),
                    "record_ids": [],
                },
            )
            entry["count"] += 1
            tool = str(attrs.get("krewkal.tool.normalized") or "other")
            entry["tools"][tool] = entry["tools"].get(tool, 0) + 1
            if record.get("run_id"):
                entry["runs"].add(str(record["run_id"]))
            entry["record_ids"].append(str(record["record_id"]))
            calls_with_hits.add(str(record["record_id"]))
    items = []
    for entry in sorted(rules.values(), key=lambda e: (-e["count"], e["rule_id"])):
        items.append(
            {
                **entry,
                "runs": sorted(entry["runs"]),
                "record_ids": entry["record_ids"][:20],
                "more": max(0, len(entry["record_ids"]) - 20),
            }
        )
    quiet = sorted(set(modes) - set(rules))
    return {
        "schema": "krewkal.trial_report/1",
        "trial": trial.to_json(),
        "decisions": decisions,
        "calls_that_would_have_been_blocked": len(calls_with_hits),
        "rules": items,
        "rules_that_never_fired": quiet,
    }


def render_trial_report(doc: dict[str, Any]) -> str:
    """Human output for ``krewkal trial report``."""
    trial = doc["trial"]
    state = "running" if trial["state"] == "active" else f"ended ({trial['end_reason']})"
    out = [
        f"KrewKal trial {trial['trial_id']} for {trial['workspace_root']}",
        f"From {trial['started_at']} to {trial['ended_at'] or trial['ends_at']}, {state}.",
        f"Every rule ran in shadow mode. {doc['decisions']} tool calls were checked.",
        "",
        "What KrewKal would have blocked or paused in your real work:",
    ]
    if not doc["rules"]:
        out.append("  Nothing. No rule would have blocked a call in this trial.")
    for rule in doc["rules"]:
        tools = ", ".join(f"{k} {v}" for k, v in sorted(rule["tools"].items()))
        verb = {"pause": "paused the run", "kill": "stopped the run"}.get(
            rule["action"], f"answered {rule['action'] or 'deny'}"
        )
        out.append(f"  {rule['count']:>4}  {rule['rule_id']} ({rule['kind']}): would have {verb}")
        out.append(f"        tools: {tools}; records: {', '.join(rule['record_ids'][:3])}")
    if doc["rules_that_never_fired"]:
        out += ["", "Rules that never fired: " + ", ".join(doc["rules_that_never_fired"])]
    if doc["rules"]:
        chosen = " ".join(r["rule_id"] for r in doc["rules"])
        out += [
            "",
            "To enforce the rules that fired (needs your approval):",
            f"  krewkal trial enforce {chosen}",
        ]
    return "\n".join(out)


# -- enforcing chosen rules ------------------------------------------------------------

_ID_LINE = re.compile(r"^(\s*)-\s+id:\s*['\"]?([A-Za-z0-9_.:-]+)['\"]?\s*(#.*)?$")
_MODE_LINE = re.compile(r"^(\s*)mode:\s*['\"]?(shadow|enforce)['\"]?(\s*#.*)?$")
_VERSION_LINE = re.compile(r"^policy_version:\s*(\d+)(\s*#.*)?$")


class EnforceError(ValueError):
    """The policy file could not be edited safely."""


def enforce_edit(text: str, rule_ids: Iterable[str]) -> tuple[str, int]:
    """Set ``mode: enforce`` on each chosen rule and raise ``policy_version`` by one.

    Edits lines in place so comments and layout stay as the person wrote them. Returns
    (new text, new version). Raises :class:`EnforceError` if a rule id is missing or the
    file does not have the simple layout this edit understands; the caller then checks the
    result by parsing it.
    """
    wanted = set(rule_ids)
    lines = text.split("\n")
    matches = [(i, m) for i, ln in enumerate(lines) if (m := _VERSION_LINE.match(ln))]
    if len(matches) != 1:
        raise EnforceError("expected one top-level 'policy_version: <n>' line")
    version_at, found = matches[0]
    version = int(found.group(1)) + 1
    lines[version_at] = f"policy_version: {version}" + (found.group(2) or "")
    done: set[str] = set()
    current: tuple[str, str] | None = None
    for index, line in enumerate(lines):
        id_match = _ID_LINE.match(line)
        if id_match:
            indent = id_match.group(1) + "  "
            current = (id_match.group(2), indent) if id_match.group(2) in wanted else None
            continue
        if current is None:
            continue
        mode = _MODE_LINE.match(line)
        if mode and mode.group(1) == current[1]:
            lines[index] = f"{mode.group(1)}mode: enforce" + (mode.group(3) or "")
            done.add(current[0])
            current = None
    missing = wanted - done
    if missing:
        raise EnforceError("rules not found with a 'mode:' line: " + ", ".join(sorted(missing)))
    return "\n".join(lines), version
