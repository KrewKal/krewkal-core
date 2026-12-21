"""The daemon side of the human-presence check (docs/contracts/human-presence.md).

The platform mechanism (macOS LocalAuthentication, Linux polkit) is a
:class:`~krewkal.core.seams.PresenceChecker`. This gate wraps it with the rules that do not
depend on the platform:

- The caller never supplies a result. The daemon builds the prompt summary and the
  request hash itself (section 2, steps 2 and 4).
- Every attempt writes a ``presence.checked`` record with the action, method, result and
  request hash, never the prompt text (step 5).
- **Prompt rate limit** (threat model X7): at most :data:`MAX_PROMPTS` prompts per
  :data:`WINDOW_S` seconds for one target (a run id, or the action when there is none),
  and at most :data:`MAX_TOTAL_PROMPTS` per :data:`TOTAL_WINDOW_S` seconds over all
  targets, so a stream of new targets (a fresh approval id each time) cannot reset it.
  Further requests fail with ``presence_failed`` and ``reason: rate_limited`` without
  showing a prompt, so an agent cannot wear the person down with a stream of prompts.
  Both limits are starting values, not measured ones.
- ``unavailable`` maps to ``presence_required``; ``cancelled``, ``failed`` and ``timeout``
  map to ``presence_failed``. Only ``ok`` lets the action go ahead.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from typing import Any

from krewkal.core.clock import Clock
from krewkal.core.errors import ApiError
from krewkal.core.ids import canonical_json, sha256_tag
from krewkal.core.seams import (
    Actor,
    PresenceChecker,
    PresenceRequest,
    PresenceResult,
    RecordSink,
)

MAX_PROMPTS = 3
WINDOW_S = 60.0
MAX_TOTAL_PROMPTS = 6
TOTAL_WINDOW_S = 300.0
_ALL = "\x00all"
MAX_SUMMARY = 600


def _ascii(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")


class PresenceGate:
    """Runs presence checks for the daemon. Thread-safe."""

    MAX_TOTAL_PROMPTS = MAX_TOTAL_PROMPTS
    TOTAL_WINDOW_S = TOTAL_WINDOW_S

    def __init__(
        self,
        checker: PresenceChecker,
        records: RecordSink,
        clock: Clock,
        os_user: Callable[[], str],
    ) -> None:
        self.checker = checker
        self.records = records
        self.clock = clock
        self._os_user = os_user
        self._lock = threading.Lock()
        self._recent: dict[str, deque[float]] = {}

    @staticmethod
    def request_hash(action: str, target: str | None, facts: dict[str, Any]) -> str:
        """SHA-256 over the canonical JSON of what the person is asked to approve."""
        return sha256_tag(canonical_json({"action": action, "target": target, "facts": facts}))

    def _rate_limited(self, key: str) -> bool:
        """True when the target or the overall limit is used up; else takes a slot in both."""
        now = self.clock.now().timestamp()
        with self._lock:
            limits = ((key, MAX_PROMPTS, WINDOW_S), (_ALL, MAX_TOTAL_PROMPTS, TOTAL_WINDOW_S))
            windows = []
            for name, most, window in limits:
                stamps = self._recent.setdefault(name, deque())
                while stamps and now - stamps[0] >= window:
                    stamps.popleft()
                if len(stamps) >= most:
                    return True
                windows.append(stamps)
            for stamps in windows:
                stamps.append(now)
            for name in [k for k, v in self._recent.items() if not v]:
                del self._recent[name]
            return False

    def _record(self, actor: dict[str, str], attrs: dict[str, Any], run_id: str | None) -> None:
        """Every attempt is recorded. If it cannot be, the action does not go ahead."""
        try:
            self.records.append("presence.checked", actor=actor, attrs=attrs, run_id=run_id)
        except Exception as exc:
            raise ApiError("recorder_unavailable", "the record could not be written") from exc

    def require(  # noqa: PLR0913 - keyword-only prompt description
        self,
        *,
        action: str,
        target: str | None,
        summary: str,
        facts: dict[str, Any],
        client_kind: str,
        peer_pid: int | None,
        run_id: str | None = None,
    ) -> str:
        """Run the check. Returns the request hash on success, raises ``ApiError``."""
        request_sha256 = self.request_hash(action, target, facts)
        text = _ascii(summary)
        if len(text) > MAX_SUMMARY:
            text = text[: MAX_SUMMARY - 3] + "..."
        attrs: dict[str, Any] = {
            "krewkal.presence.action": action,
            "krewkal.presence.method": self.checker.method,
            "krewkal.presence.request_sha256": request_sha256,
        }
        actor = Actor(kind="person", os_user=self._os_user()[:64]).to_dict()
        if self._rate_limited(target or action):
            attrs["krewkal.presence.result"] = "failed"
            attrs["error.type"] = "rate_limited"
            self._record(actor, attrs, run_id)
            raise ApiError(
                "presence_failed",
                "too many presence prompts for this target; wait a minute",
                reason="rate_limited",
            )
        result = self.checker.check(
            PresenceRequest(
                action=action,
                summary=text,
                request_sha256=request_sha256,
                client_kind=client_kind,
                peer_pid=peer_pid,
            )
        )
        attrs["krewkal.presence.result"] = result.value
        self._record(actor, attrs, run_id)
        if result is PresenceResult.OK:
            return request_sha256
        if result is PresenceResult.UNAVAILABLE:
            raise ApiError(
                "presence_required",
                "no human-presence mechanism is available on this machine",
                method=self.checker.method,
            )
        raise ApiError("presence_failed", f"presence check {result.value}", result=result.value)
