"""Test helpers for core tests: in-memory secrets, a hand-moved clock, a scripted
presence mechanism, and builders for task files and approved policies."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from krewkal.core.runs import Caller, root_sha256
from krewkal.core.seams import PresenceRequest, PresenceResult
from krewkal.core.store import ApprovedPolicy, Store

T0 = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)


class MemorySecrets:
    """A real in-process secret backend for tests (the OS keychain stays untouched)."""

    kind = "memory"

    def __init__(self) -> None:
        self.items: dict[str, bytes] = {}

    def get(self, account: str) -> bytes | None:
        return self.items.get(account)

    def set(self, account: str, secret: bytes) -> None:
        self.items[account] = secret

    def delete(self, account: str) -> None:
        self.items.pop(account, None)


class StepClock:
    """A clock the test moves by hand."""

    def __init__(self, start: datetime = T0) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, **kwargs: float) -> None:
        self.current += timedelta(**kwargs)


class ScriptedPresence:
    """A presence mechanism that returns a scripted result and remembers requests.

    It stands in for the OS prompt, which tests cannot answer. The code under test is
    the gate and the run manager, not the platform mechanism.
    """

    method = "test"

    def __init__(self, result: PresenceResult = PresenceResult.OK) -> None:
        self.result = result
        self.requests: list[PresenceRequest] = []

    def check(self, request: PresenceRequest) -> PresenceResult:
        self.requests.append(request)
        return self.result


CODE_TASK = """# Task: Create Email Validator Function

## Description
Write a validator.

## Technical Requirements
Python.

## Acceptance Criteria
Tests pass.
"""


def write_task(workspace: Path, front: str = "", name: str = "task.md") -> Path:
    path = workspace / name
    text = f"---\n{front}---\n{CODE_TASK}" if front else CODE_TASK
    path.write_text(text, encoding="utf-8")
    return path


def approve_policy(store: Store, workspace: Path, doc: dict[str, Any] | None = None) -> None:
    root = str(workspace.resolve())
    body = doc or {"schema": "krewkal.policy/1", "policy_version": 1, "rules": []}
    store.set_approved_policy(
        ApprovedPolicy(
            root_sha256=root_sha256(root),
            sha256="sha256:" + "ab" * 32,
            policy_version=int(body.get("policy_version", 1)),
            applied_at="2026-12-21T00:00:00.000Z",
            doc=body,
        )
    )


CLI = Caller(client_kind="cli", peer_pid=4242, os_user="tester", uid=501)
