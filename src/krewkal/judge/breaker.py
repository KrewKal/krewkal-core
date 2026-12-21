"""Per-profile circuit breaker (docs/contracts/judge.md section 5).

Five consecutive errors open the breaker for 60 s. After that one trial call is let through:
success closes it, failure opens it for another 60 s. While open, calls are skipped and
counted as errors by the caller.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

THRESHOLD = 5
OPEN_S = 60.0


class CircuitBreaker:
    """Thread-safe; ``clock`` returns monotonic seconds."""

    def __init__(
        self,
        threshold: int = THRESHOLD,
        open_s: float = OPEN_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = threshold
        self.open_s = open_s
        self.clock = clock
        self.failures = 0
        self.opened_at: float | None = None
        self._trial = False
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        """``closed``, ``open`` or ``half_open``."""
        with self._lock:
            return self._state()

    def _state(self) -> str:
        if self.opened_at is None:
            return "closed"
        if self.clock() - self.opened_at >= self.open_s:
            return "half_open"
        return "open"

    def allow(self) -> bool:
        """Whether a call may go out now. In half-open state only one trial at a time."""
        with self._lock:
            state = self._state()
            if state == "closed":
                return True
            if state == "half_open" and not self._trial:
                self._trial = True
                return True
            return False

    def success(self) -> None:
        """A call succeeded: close."""
        with self._lock:
            self.failures = 0
            self.opened_at = None
            self._trial = False

    def failure(self) -> None:
        """A call failed: count, and open at the threshold or after a failed trial."""
        with self._lock:
            self.failures += 1
            if self._trial or self.failures >= self.threshold:
                self.opened_at = self.clock()
            self._trial = False
