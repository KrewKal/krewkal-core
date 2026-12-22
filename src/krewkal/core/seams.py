"""Interfaces core calls but other subpackages implement.

- :class:`RecordSink`: the recorder appends content-free records to the chain.
- :class:`PresenceChecker`: the human-presence check (docs/contracts/human-presence.md).
- :class:`TaskLoader`: reads and validates a task file (docs/contracts/task-file.md).

Core ships safe defaults. :class:`UnavailablePresence` makes every presence-gated action
fail with ``presence_required``, which is the contract's behaviour when no mechanism is
available; it never approves. :class:`MemoryRecordSink` keeps records in a list for tests
and for a daemon started before the recorder is wired in.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol

ActorKind = Literal["agent", "person", "daemon", "box", "judge"]


@dataclass(frozen=True)
class Actor:
    """Who caused a record (record.schema.json ``actor``)."""

    kind: ActorKind
    agent_ref: str | None = None
    tool: str | None = None
    os_user: str | None = None

    def to_dict(self) -> dict[str, str]:
        """Schema form; unset fields are left out."""
        out: dict[str, str] = {"kind": self.kind}
        for name in ("agent_ref", "tool", "os_user"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        return out


DAEMON = Actor(kind="daemon")


class RecordSink(Protocol):
    """Appends one record to the chain. Raises on failure (``recorder_unavailable``).

    The signature matches the recorder's ``Recorder.append``, so the recorder can be
    passed in directly.
    """

    def append(
        self,
        record_type: str,
        /,
        *,
        actor: Mapping[str, str],
        attrs: Mapping[str, Any] | None = None,
        run_id: str | None = None,
    ) -> object:
        """Append a record of ``record_type`` with content-free ``attrs``."""
        ...


@dataclass
class MemoryRecordSink:
    """Keeps records in memory. Used in tests and until the recorder is wired in.

    Set ``fail`` to make every append raise, to test ``recorder_unavailable`` paths.
    """

    records: list[dict[str, Any]] = field(default_factory=list)
    fail: bool = False
    #: Called with each record after it is kept (the daemon's surfaces watcher).
    observer: Callable[[object], None] | None = None

    def append(
        self,
        record_type: str,
        /,
        *,
        actor: Mapping[str, str],
        attrs: Mapping[str, Any] | None = None,
        run_id: str | None = None,
    ) -> object:
        """Keep the record."""
        if self.fail:
            raise OSError("record sink is failing")
        record = {
            "type": record_type,
            "run_id": run_id,
            "actor": dict(actor),
            "attrs": dict(attrs or {}),
        }
        self.records.append(record)
        if self.observer is not None:
            self.observer(record)
        return record

    def of_type(self, record_type: str) -> list[dict[str, Any]]:
        """Records of one type, oldest first."""
        return [r for r in self.records if r["type"] == record_type]


class PresenceResult(StrEnum):
    """Outcome of one presence check (human-presence.md section 2, step 5)."""

    OK = "ok"
    CANCELLED = "cancelled"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"


@dataclass(frozen=True)
class PresenceRequest:
    """What the daemon asks the person to confirm. The summary is daemon-generated ASCII."""

    action: str
    summary: str
    request_sha256: str
    client_kind: str
    peer_pid: int | None


class PresenceChecker(Protocol):
    """Runs the OS authentication prompt. Never takes an answer from the caller."""

    @property
    def method(self) -> str:
        """Name of the mechanism, recorded in ``presence.checked``."""
        ...

    def check(self, request: PresenceRequest) -> PresenceResult:
        """Show the prompt and wait for the result."""
        ...


class UnavailablePresence:
    """No presence mechanism: every check is ``unavailable``."""

    method = "none"

    def check(self, request: PresenceRequest) -> PresenceResult:
        """Always unavailable."""
        return PresenceResult.UNAVAILABLE


@dataclass(frozen=True)
class LoadedTask:
    """A task file read once at run start."""

    rel_path: str
    sha256: str
    format: Literal["code_task", "sop"]
    title: str
    front_matter: dict[str, Any] | None
    size: int
    text: str = ""
    """The task text the off-task drift score compares posts with (task-file.md 1.1)."""
    acceptance_criteria: tuple[str, ...] = ()
    reference_paths: tuple[str, ...] = ()


class TaskLoader(Protocol):
    """Reads a task file inside a workspace. Raises ``ApiError('task_invalid')``."""

    def load(self, workspace_root: str, task_path: str) -> LoadedTask:
        """Read, hash and validate the task file."""
        ...
