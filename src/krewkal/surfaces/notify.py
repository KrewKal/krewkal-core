"""Desktop notifications for action-needed events (surfaces.md section 4).

Off unless the person turns them on (``krewkal notify on``, ``[surfaces] notify = true``).
Only events where a person must act raise one:

- a run paused by KrewKal (drift, a cap, a policy rule, a detection, lost contact);
- a run stopped by a kill file, a policy rule or a detection, or by its deadline;
- a tool call waiting for approval;
- lessons waiting for approval (only with ``notify_lessons = true``; batched).

A pause or kill the person made themselves raises nothing: they already know.

Text holds counts, the run id, the reason and the command to type; never post or lesson
text, paths or tool input, because notifications can show on a lock screen. Delivery uses
``terminal-notifier`` or ``osascript`` on macOS and ``notify-send`` on Linux, with the text
passed as arguments (never through a shell or interpolated into a script). When none is
installed, nothing is shown and the reason is logged.
"""

from __future__ import annotations

import logging
import platform
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

log = logging.getLogger("krewkal.surfaces")

SEND_TIMEOUT_S = 5.0
HOURLY_CAP = 12
LESSON_INTERVAL = timedelta(hours=1)
APPROVAL_INTERVAL = timedelta(minutes=5)
QUIET_HOURS = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])-([01][0-9]|2[0-3]):([0-5][0-9])$")
#: Kinds that show during quiet hours: the run is stopped or paused and waits for a person.
URGENT = frozenset({"paused", "stopped", "deadline"})
SYSTEM_PAUSES = frozenset(
    {"drift_threshold", "cap_reached", "policy_rule", "high_severity_detection", "heartbeat_gap"}
)
SYSTEM_KILLS = frozenset({"kill_file", "policy_rule", "high_severity_detection"})
PAUSE_TEXT = {
    "drift_threshold": "drift",
    "cap_reached": "a cap was reached",
    "policy_rule": "a policy rule",
    "high_severity_detection": "a high-severity detection",
    "heartbeat_gap": "KrewKal lost contact with the run",
}

Sender = Callable[[str, str], bool]


@dataclass(frozen=True)
class Settings:
    """The ``[surfaces]`` table of the user config, with defaults."""

    notify: bool = False
    notify_lessons: bool = False
    run_summary: bool = True
    quiet_hours: str | None = None

    @classmethod
    def from_config(cls, data: dict[str, Any] | None) -> Settings:
        """Read ``[surfaces]``; anything missing or malformed keeps its default."""
        table = (data or {}).get("surfaces")
        if not isinstance(table, dict):
            return cls()
        quiet = table.get("quiet_hours")
        return cls(
            notify=table.get("notify") is True,
            notify_lessons=table.get("notify_lessons") is True,
            run_summary=table.get("run_summary") is not False,
            quiet_hours=quiet if isinstance(quiet, str) and QUIET_HOURS.match(quiet) else None,
        )


def in_quiet_hours(spec: str | None, now: datetime) -> bool:
    """True when local time ``now`` is inside ``HH:MM-HH:MM`` (may cross midnight)."""
    if not spec:
        return False
    found = QUIET_HOURS.match(spec)
    if not found:
        return False
    start = time(int(found.group(1)), int(found.group(2)))
    end = time(int(found.group(3)), int(found.group(4)))
    current = now.time()
    if start == end:
        return False
    if start < end:
        return start <= current < end
    return current >= start or current < end


@dataclass(frozen=True)
class Message:
    """One notification: a key for rate limiting, a title and one line."""

    kind: str
    key: str
    title: str
    body: str


def _short(run_id: str) -> str:
    return run_id[-6:] if len(run_id) > 6 else run_id


def message_for(record: dict[str, Any]) -> Message | None:  # noqa: PLR0911 - one return per event
    """The notification a record calls for, if any. Content-free by construction."""
    kind = record.get("type")
    run_id = str(record.get("run_id") or "")
    raw = record.get("attrs")
    attrs: dict[str, Any] = raw if isinstance(raw, dict) else {}
    if kind == "run.state_changed":
        state = attrs.get("krewkal.run.state")
        reason = str(attrs.get("krewkal.run.state_reason", ""))
        if state == "paused" and reason in SYSTEM_PAUSES:
            hint = (
                "End it: krewkal run end"
                if reason == "cap_reached"
                else "Resume: krewkal run resume   Kill: krewkal run kill"
            )
            return Message(
                "paused",
                f"paused:{run_id}:{reason}",
                f"KrewKal: run paused ({PAUSE_TEXT.get(reason, reason)})",
                f"Run ...{_short(run_id)} is waiting for you. {hint}",
            )
        if state == "killed" and reason in SYSTEM_KILLS:
            return Message(
                "stopped",
                f"stopped:{run_id}",
                f"KrewKal: run stopped ({reason.replace('_', ' ')})",
                f"Run ...{_short(run_id)}. Details: krewkal run status",
            )
        if state == "expired":
            return Message(
                "deadline",
                f"deadline:{run_id}",
                "KrewKal: run stopped (deadline reached)",
                f"Run ...{_short(run_id)}. Details: krewkal run status",
            )
        return None
    if kind == "approval.requested":
        return Message(
            "approval",
            f"approval:{run_id}",
            "KrewKal: a tool call is waiting for your approval",
            f"Run ...{_short(run_id)}. See: krewkal run status, then krewkal approve <id>",
        )
    if kind == "lesson.kept":
        return Message(
            "lesson",
            "lesson",
            "KrewKal: a lesson is waiting for you",
            "An agent proposed a lesson. Review: krewkal board --lessons",
        )
    return None


def _run(argv: Sequence[str]) -> bool:
    try:
        done = subprocess.run(  # noqa: S603 - fixed tool, text passed as arguments
            list(argv), capture_output=True, timeout=SEND_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("notification not shown: %s", type(exc).__name__)
        return False
    return done.returncode == 0


def backend(
    system: str | None = None, which: Callable[[str], str | None] = shutil.which
) -> list[str] | None:
    """The argv prefix that shows a notification here, or ``None``."""
    system = system or platform.system()
    if system == "Darwin":
        notifier = which("terminal-notifier")
        if notifier:
            return [notifier, "-group", "krewkal", "-title"]
        osascript = which("osascript")
        if osascript:
            # The text arrives as arguments of the run handler, never inside the script.
            return [
                osascript,
                "-e",
                "on run argv",
                "-e",
                "display notification (item 2 of argv) with title (item 1 of argv)",
                "-e",
                "end run",
            ]
        return None
    if system == "Linux":
        send = which("notify-send")
        return [send, "--app-name=KrewKal"] if send else None
    return None


def argv_for(prefix: Sequence[str], title: str, body: str) -> list[str]:
    """The full command for one notification."""
    if prefix and prefix[-1] == "-title":  # terminal-notifier
        return [*prefix, title, "-message", body]
    return [*prefix, title, body]


def system_sender(title: str, body: str) -> bool:
    """Show a notification with the platform tool. False when none is available."""
    prefix = backend()
    if prefix is None:
        log.info("no notification tool found (terminal-notifier, osascript, notify-send)")
        return False
    return _run(argv_for(prefix, title, body))


@dataclass
class Notifier:
    """Rate-limits and sends. Thread-safe; sending happens on a short-lived thread."""

    sender: Sender = system_sender
    settings: Settings = field(default_factory=Settings)
    background: bool = True
    sent: list[Message] = field(default_factory=list)
    _last: dict[str, datetime] = field(default_factory=dict)
    _hour: list[datetime] = field(default_factory=list)
    _pending_lessons: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _allowed(self, msg: Message, now: datetime) -> bool:
        last = self._last.get(msg.key)
        if msg.kind in ("stopped", "deadline") and last is not None:
            return False  # once per run
        if msg.kind == "paused" and last is not None and now - last < APPROVAL_INTERVAL:
            return False
        if msg.kind == "approval" and last is not None and now - last < APPROVAL_INTERVAL:
            return False
        if msg.kind == "lesson" and last is not None and now - last < LESSON_INTERVAL:
            return False
        self._hour = [t for t in self._hour if now - t < timedelta(hours=1)]
        return len(self._hour) < HOURLY_CAP

    def handle(self, record: dict[str, Any], now: datetime) -> Message | None:
        """Send the notification ``record`` calls for, if settings and limits allow it.

        ``now`` is local wall-clock time (for quiet hours). Returns what was sent.
        """
        msg = message_for(record)
        if msg is None or not self.settings.notify:
            return None
        if msg.kind == "lesson" and not self.settings.notify_lessons:
            return None
        with self._lock:
            if msg.kind not in URGENT and in_quiet_hours(self.settings.quiet_hours, now):
                if msg.kind == "lesson":
                    self._pending_lessons += 1
                return None
            if msg.kind == "lesson":
                self._pending_lessons += 1
            if not self._allowed(msg, now):
                return None
            if msg.kind == "lesson":
                count = self._pending_lessons
                self._pending_lessons = 0
                if count > 1:
                    msg = Message(
                        msg.kind,
                        msg.key,
                        f"KrewKal: {count} lessons are waiting for you",
                        "Agents proposed lessons. Review: krewkal board --lessons",
                    )
            self._last[msg.key] = now
            self._hour.append(now)
            self.sent.append(msg)
        self._deliver(msg)
        return msg

    def _deliver(self, msg: Message) -> None:
        if not self.background:
            self.sender(msg.title, msg.body)
            return
        thread = threading.Thread(
            target=self.sender, args=(msg.title, msg.body), name="krewkal-notify", daemon=True
        )
        thread.start()


__all__ = [
    "Message",
    "Notifier",
    "Settings",
    "argv_for",
    "backend",
    "in_quiet_hours",
    "message_for",
    "system_sender",
]
