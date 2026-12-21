"""Confirm approvals (decision.md section 6).

An approval request is bound to SHA-256 over the canonical JSON of
``{run_id, agent_ref, tool_name, tool_input}`` and expires 10 minutes after it is made.
A person grants it through the presence check. The grant is single use: the next call
from the same agent with the same request hash before expiry proceeds once. Text inside a
call that claims approval never satisfies a Confirm.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Literal

from krewkal.core.ids import iso_ms, new_id

APPROVAL_TTL = timedelta(minutes=10)
Status = Literal["pending", "granted", "denied", "used", "expired"]


def request_sha256(run_id: str, agent_ref: str, tool_name: str, tool_input: Any) -> str:
    """The hash an approval is bound to."""
    body = {"run_id": run_id, "agent_ref": agent_ref, "tool_name": tool_name}
    body["tool_input"] = tool_input
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(raw.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Approval:
    """One Confirm request and its state."""

    approval_id: str
    run_id: str
    agent_ref: str
    tool_name: str
    summary: str
    request_sha256: str
    created_at: datetime
    expires_at: datetime
    status: Status = "pending"

    def to_dict(self) -> dict[str, Any]:
        """API form for ``approval.list``."""
        return {
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "agent_ref": self.agent_ref,
            "tool_name": self.tool_name,
            "summary": self.summary,
            "request_sha256": self.request_sha256,
            "created_at": iso_ms(self.created_at),
            "expires_at": iso_ms(self.expires_at),
            "status": self.status,
        }


@dataclass
class ApprovalStore:
    """In-memory approvals for the daemon. Thread-safe."""

    _items: dict[str, Approval] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def create(  # noqa: PLR0913
        self,
        *,
        run_id: str,
        agent_ref: str,
        tool_name: str,
        tool_input: Any,
        summary: str,
        now: datetime,
    ) -> Approval:
        """Open a pending approval, or return the pending one for the same request."""
        digest = request_sha256(run_id, agent_ref, tool_name, tool_input)
        with self._lock:
            for item in self._items.values():
                if (
                    item.request_sha256 == digest
                    and item.status == "pending"
                    and now < item.expires_at
                ):
                    return item
            approval = Approval(
                approval_id=new_id("apr", now),
                run_id=run_id,
                agent_ref=agent_ref,
                tool_name=tool_name,
                summary=summary[:200],
                request_sha256=digest,
                created_at=now,
                expires_at=now + APPROVAL_TTL,
            )
            self._items[approval.approval_id] = approval
            return approval

    def get(self, approval_id: str, now: datetime) -> Approval | None:
        """Current state, with expiry applied."""
        with self._lock:
            item = self._items.get(approval_id)
            if (
                item is not None
                and item.status in ("pending", "granted")
                and now >= item.expires_at
            ):
                item = replace(item, status="expired")
                self._items[approval_id] = item
            return item

    def list(self, now: datetime, run_id: str | None = None) -> list[Approval]:
        """Every approval, oldest first, optionally for one run."""
        ids = sorted(self._items)
        items = [self.get(i, now) for i in ids]
        return [i for i in items if i is not None and (run_id is None or i.run_id == run_id)]

    def set_status(self, approval_id: str, status: Status) -> Approval:
        """Move to ``granted`` or ``denied``. Raises ``KeyError`` when unknown."""
        with self._lock:
            item = replace(self._items[approval_id], status=status)
            self._items[approval_id] = item
            return item

    def consume(self, run_id: str, agent_ref: str, digest: str, now: datetime) -> str | None:
        """Use a granted approval for this exact request once; return its id."""
        with self._lock:
            for key, item in self._items.items():
                if (
                    item.status == "granted"
                    and item.run_id == run_id
                    and item.agent_ref == agent_ref
                    and item.request_sha256 == digest
                    and now < item.expires_at
                ):
                    self._items[key] = replace(item, status="used")
                    return item.approval_id
        return None
