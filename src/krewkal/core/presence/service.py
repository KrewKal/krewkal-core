"""The daemon side of the human-presence check (human-presence.md section 2).

``PresenceService.require`` is the only way a presence-gated action proceeds:

1. It builds the prompt text from the request (the caller never supplies it, X7).
2. It applies a prompt rate limit, so an agent cannot wear the person down with
   repeated prompts (X7).
3. It runs the platform check and waits up to 120 s.
4. On success it issues a single-use grant bound to the request hash, valid 60 s; the
   action consumes it. Replaying a request prompts again.
5. Every attempt writes a ``presence.checked`` record without the prompt text.

Failures raise ``ApiError``: ``presence_required`` when no mechanism can run (CLI exit 4)
and ``presence_failed`` when the person cancelled, authentication failed, it timed out,
or the rate limit was hit.
"""

from __future__ import annotations

import os
import pwd
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from krewkal.core.errors import ApiError
from krewkal.core.presence.actions import Action
from krewkal.core.presence.request import PresenceRequest
from krewkal.core.presence.results import Provider, Result
from krewkal.core.presence.testmode import ScriptedProvider, scripted_result

PROMPT_TIMEOUT_S = 120.0
GRANT_TTL_S = 60.0
# At most this many prompts in the window. A starting value, not a measured one.
RATE_LIMIT_PROMPTS = 6
RATE_LIMIT_WINDOW_S = 300.0


class RecordSink(Protocol):
    """Where ``presence.checked`` records go (the recorder in the daemon)."""

    def append(
        self, type_: str, *, run_id: str | None, actor: dict[str, Any], attrs: dict[str, Any]
    ) -> None:
        """Append one content-free record."""
        ...


@dataclass
class MemorySink:
    """Keeps records in a list. Used in tests and before the recorder is wired in."""

    records: list[dict[str, Any]] = field(default_factory=list)

    def append(
        self, type_: str, *, run_id: str | None, actor: dict[str, Any], attrs: dict[str, Any]
    ) -> None:
        """Keep the record."""
        self.records.append({"type": type_, "run_id": run_id, "actor": actor, "attrs": attrs})

    def of_type(self, type_: str) -> list[dict[str, Any]]:
        """Records of one type, oldest first."""
        return [r for r in self.records if r["type"] == type_]


@dataclass(frozen=True)
class Grant:
    """Proof that a person approved one exact request, usable once."""

    request_sha256: str
    method: str
    expires_at: float


def os_user() -> str:
    """The daemon's OS user name."""
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return str(os.getuid())


def platform_provider(home: Path, *, linux_fallback: str = "none") -> Provider | None:
    """The real mechanism for this OS, or ``None`` when there is none."""
    if sys.platform == "darwin":
        from krewkal.core.presence.macos_auth import HELPER_NAME, MacOSProvider  # noqa: PLC0415

        provider = MacOSProvider(helper=home / "bin" / HELPER_NAME)
        provider.pin()
        return provider
    if sys.platform.startswith("linux"):
        from krewkal.core.presence.linux_auth import (  # noqa: PLC0415
            PolkitProvider,
            SudoProvider,
        )

        polkit = PolkitProvider()
        if polkit.unavailable_reason(None) is None or linux_fallback != "sudo":
            return polkit
        return SudoProvider()
    return None


@dataclass
class PresenceService:
    """Runs presence checks for the daemon. Thread-safe."""

    home: Path
    records: RecordSink
    provider: Provider | None = None
    env: Mapping[str, str] | None = None
    clock: Callable[[], float] = time.monotonic
    _grants: dict[str, Grant] = field(default_factory=dict)
    _prompts: deque[float] = field(default_factory=deque)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _check_lock: threading.Lock = field(default_factory=threading.Lock)

    def active_provider(self) -> Provider | None:
        """Test mode if every rule in ``testmode`` holds, else the platform provider."""
        scripted = scripted_result(self.home, self.env)
        if scripted is not None:
            return ScriptedProvider(scripted)
        return self.provider

    def status(self) -> dict[str, Any]:
        """What ``doctor`` reports: method and why it cannot run, if it cannot."""
        provider = self.active_provider()
        if provider is None:
            return {"method": "none", "available": False, "detail": "no mechanism on this OS"}
        reason = provider.unavailable_reason(None)
        return {
            "method": provider.method,
            "available": reason is None,
            "detail": reason or "ready",
        }

    def require(self, request: PresenceRequest) -> Grant:
        """Prompt the person for ``request``; return a grant or raise ``ApiError``."""
        provider = self.active_provider()
        method = provider.method if provider is not None else "none"
        if provider is None:
            self._record(request, method, Result.UNAVAILABLE)
            raise ApiError("presence_required", "No presence check is available here.")
        reason = provider.unavailable_reason(request)
        if reason is not None:
            self._record(request, method, Result.UNAVAILABLE)
            raise ApiError("presence_required", f"Presence check unavailable: {reason}.")
        if not self._take_prompt_slot():
            self._record(request, method, Result.FAILED, rate_limited=True)
            raise ApiError(
                "presence_failed", "Too many approval prompts in a short time. Wait and retry."
            )
        # One OS prompt at a time, so prompts cannot be stacked behind each other.
        with self._check_lock:
            result = provider.check(request, request.summary(), PROMPT_TIMEOUT_S)
        self._record(request, method, result)
        if result is Result.UNAVAILABLE:
            raise ApiError("presence_required", "Presence check unavailable.")
        if result is not Result.OK:
            raise ApiError("presence_failed", f"Presence check {result.value}.")
        grant = Grant(request.request_sha256, method, self.clock() + GRANT_TTL_S)
        with self._lock:
            self._grants[grant.request_sha256] = grant
        return grant

    def consume(self, grant: Grant) -> None:
        """Use a grant once. Raises ``presence_failed`` if unknown, used or expired."""
        with self._lock:
            held = self._grants.pop(grant.request_sha256, None)
        if held is None or held != grant or self.clock() > held.expires_at:
            raise ApiError("presence_failed", "The approval was already used or has expired.")

    def _take_prompt_slot(self) -> bool:
        now = self.clock()
        with self._lock:
            while self._prompts and now - self._prompts[0] > RATE_LIMIT_WINDOW_S:
                self._prompts.popleft()
            if len(self._prompts) >= RATE_LIMIT_PROMPTS:
                return False
            self._prompts.append(now)
            return True

    def _record(
        self, request: PresenceRequest, method: str, result: Result, *, rate_limited: bool = False
    ) -> None:
        attrs: dict[str, Any] = {
            "action": request.action.value,
            "method": method,
            "result": result.value,
            "os_user": os_user(),
            "request_sha256": request.request_sha256,
            "client_kind": request.client_kind,
            "self_approval": True,
        }
        if request.peer_pid is not None:
            attrs["peer_pid"] = request.peer_pid
        if rate_limited:
            attrs["rate_limited"] = True
        self.records.append(
            "presence.checked",
            run_id=request.run_id,
            actor={"kind": "person", "os_user": attrs["os_user"]},
            attrs=attrs,
        )


class SeamRequest(Protocol):
    """The request shape of core's ``PresenceChecker`` seam (``krewkal.core.seams``)."""

    @property
    def action(self) -> str:
        """Action name, for example ``run_start``."""
        ...

    @property
    def summary(self) -> str:
        """Daemon-generated ASCII prompt text."""
        ...

    @property
    def request_sha256(self) -> str:
        """Hash the grant is bound to."""
        ...

    @property
    def client_kind(self) -> str:
        """Self-declared client kind."""
        ...

    @property
    def peer_pid(self) -> int | None:
        """Requesting process, where the OS gives it."""
        ...


@dataclass
class SeamChecker:
    """Adapts the platform providers to core's ``PresenceChecker`` seam.

    Core's presence gate builds the summary, rate-limits and records; this adapter only
    selects the mechanism (test mode or platform) and shows the OS prompt. ``check``
    returns ``result_type(value)`` so the gate gets its own result enum.
    """

    home: Path
    provider: Provider | None = None
    env: Mapping[str, str] | None = None
    result_type: Callable[[str], Any] = Result

    @property
    def method(self) -> str:
        """Method name of the mechanism that would run now."""
        active = self._active()
        return active.method if active is not None else "none"

    def _active(self) -> Provider | None:
        scripted = scripted_result(self.home, self.env)
        return ScriptedProvider(scripted) if scripted is not None else self.provider

    def check(self, request: SeamRequest) -> Any:
        """Show the prompt for ``request`` and return the result."""
        provider = self._active()
        try:
            action = Action(request.action)
        except ValueError:
            return self.result_type(Result.FAILED.value)
        own = PresenceRequest(
            action=action,
            target=request.request_sha256,
            params={"request_sha256": request.request_sha256},
            client_kind=request.client_kind,
            peer_pid=request.peer_pid,
        )
        if provider is None or provider.unavailable_reason(own) is not None:
            return self.result_type(Result.UNAVAILABLE.value)
        result = provider.check(own, request.summary, PROMPT_TIMEOUT_S)
        return self.result_type(result.value)


__all__ = [
    "Action",
    "Grant",
    "MemorySink",
    "PresenceRequest",
    "PresenceService",
    "Result",
    "SeamChecker",
]
