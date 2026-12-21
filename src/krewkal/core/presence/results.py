"""Presence results and the provider interface shared by every platform."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from krewkal.core.presence.request import PresenceRequest


class Result(StrEnum):
    """Outcome of one presence check (human-presence.md section 2, step 5)."""

    OK = "ok"
    CANCELLED = "cancelled"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"


class Provider(Protocol):
    """A platform mechanism that asks the person at the machine."""

    @property
    def method(self) -> str:
        """Name recorded in ``presence.checked``, for example ``macos_local_auth``."""
        ...

    def unavailable_reason(self, request: PresenceRequest | None) -> str | None:
        """Why the mechanism cannot run now, or ``None`` when it can."""
        ...

    def check(self, request: PresenceRequest, reason: str, timeout: float) -> Result:
        """Show the OS prompt with ``reason`` and wait for the person."""
        ...
