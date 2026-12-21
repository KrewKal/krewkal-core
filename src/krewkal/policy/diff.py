"""Rule-level policy diff and the ``builtin.policy_unapproved`` check (policy.md section 3).

:func:`diff` compares the approved policy with the file on disk. Rules are matched by
``id``; a rule whose content changed is listed under ``changed`` with the names of the
keys that differ. Top-level settings (``defaults``, ``limits``, ``egress``,
``builtin_modes`` and the rest) are compared as wholes and listed under ``settings``.
The output holds ids and key names only, so it can go into a presence prompt or a log.

:class:`UnapprovedWatch` decides when the daemon raises ``builtin.policy_unapproved``:
when the file on disk differs from the approved copy, once per new file hash per
workspace. A file that fails to parse counts as different. Comments and formatting do
not: the comparison uses the canonical policy hash.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from krewkal.policy.policy_file import MAX_POLICY_BYTES, POLICY_REL_PATH, PolicyError, parse_policy

UNAPPROVED = "builtin.policy_unapproved"
CHECK_INTERVAL_S = 60


def _rules(doc: Mapping[str, Any] | None) -> dict[str, Mapping[str, Any]]:
    return {str(r["id"]): r for r in (doc or {}).get("rules", []) if isinstance(r, Mapping)}


def diff(approved: Mapping[str, Any] | None, candidate: Mapping[str, Any]) -> dict[str, Any]:
    """``{added, removed, changed, settings, mode_changes}`` from approved to candidate."""
    old, new = _rules(approved), _rules(candidate)
    changed = []
    mode_changes = []
    for rule_id in old.keys() & new.keys():
        keys = sorted(k for k in old[rule_id].keys() | new[rule_id].keys()
                      if old[rule_id].get(k) != new[rule_id].get(k))  # fmt: skip
        if keys:
            changed.append({"id": rule_id, "keys": keys})
        if "mode" in keys:
            mode_changes.append(
                {"id": rule_id, "from": old[rule_id].get("mode"), "to": new[rule_id].get("mode")}
            )
    order = list(new)
    if [i for i in order if i in old] != [i for i in old if i in new]:
        changed.append({"id": "(rule order)", "keys": ["order"]})
    settings = sorted(
        k
        for k in ((approved or {}).keys() | candidate.keys()) - {"rules", "policy_version"}
        if (approved or {}).get(k) != candidate.get(k)
    )
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": sorted(changed, key=lambda c: c["id"]),
        "settings": settings,
        "mode_changes": sorted(mode_changes, key=lambda c: str(c["id"])),
        "version": {
            "approved": (approved or {}).get("policy_version"),
            "file": candidate.get("policy_version"),
        },
    }


def summary(result: Mapping[str, Any]) -> str:
    """One line for the presence prompt."""
    parts = []
    for key in ("added", "removed"):
        if result[key]:
            parts.append(f"{key} {', '.join(result[key][:8])}")
    if result["changed"]:
        parts.append("changed " + ", ".join(c["id"] for c in result["changed"][:8]))
    for change in result["mode_changes"][:8]:
        parts.append(f"{change['id']} {change['from']}->{change['to']}")
    if result["settings"]:
        parts.append("settings " + ", ".join(result["settings"][:8]))
    return "; ".join(parts) or "no rule changes"


@dataclass(frozen=True)
class FileState:
    """The policy file on disk: its bytes hash, and its canonical hash if it parses."""

    file_sha256: str | None
    sha256: str | None


def file_state(workspace_root: Path) -> FileState:
    """Hash the workspace policy file. A missing file has the file hash ``missing``."""
    path = workspace_root / POLICY_REL_PATH
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_POLICY_BYTES + 1)
    except OSError:
        return FileState("missing", None)
    file_hash = "sha256:" + hashlib.sha256(raw).hexdigest()
    try:
        return FileState(file_hash, parse_policy(raw).sha256)
    except PolicyError:
        return FileState(file_hash, None)


@dataclass
class UnapprovedWatch:
    """Remembers which file hashes were already alerted, per workspace."""

    interval_s: float = CHECK_INTERVAL_S
    _checked: dict[str, float] = field(default_factory=dict)
    _alerted: dict[str, set[str]] = field(default_factory=dict)

    def due(self, root_sha256: str, now_s: float) -> bool:
        """At most one check per workspace per ``interval_s``."""
        last = self._checked.get(root_sha256)
        if last is not None and now_s - last < self.interval_s:
            return False
        self._checked[root_sha256] = now_s
        return True

    def should_alert(self, root_sha256: str, approved_sha256: str, state: FileState) -> bool:
        """True once per new file hash that differs from the approved copy."""
        if state.file_sha256 is None or state.sha256 == approved_sha256:
            return False
        seen = self._alerted.setdefault(root_sha256, set())
        if state.file_sha256 in seen:
            return False
        seen.add(state.file_sha256)
        return True
