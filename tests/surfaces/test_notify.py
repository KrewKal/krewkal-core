"""Action-needed notifications (surfaces.md section 4): which events, how often, what text.

Nothing here shows a real notification: the sender is a list. The platform commands are
checked as argv, so the text is never inside a script or a shell string.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from krewkal.surfaces.notify import (
    HOURLY_CAP,
    Notifier,
    Settings,
    argv_for,
    backend,
    in_quiet_hours,
    message_for,
)

RUN = "run_01JF8Z0A1B2C3D4E5F6G7H8J9K"
RUN2 = "run_01JF8Z0A1B2C3D4E5F6G7H8J9M"
NOON = datetime(2026, 12, 21, 12, 0, 0).astimezone()


def _state(state: str, reason: str, run_id: str = RUN) -> dict[str, Any]:
    return {
        "type": "run.state_changed",
        "run_id": run_id,
        "attrs": {"krewkal.run.state": state, "krewkal.run.state_reason": reason},
    }


LESSON = {"type": "lesson.kept", "run_id": RUN, "attrs": {"krewkal.lesson.id": "les_1"}}
APPROVAL = {"type": "approval.requested", "run_id": RUN, "attrs": {"krewkal.approval.id": "a"}}


@pytest.mark.parametrize(
    ("record", "kind"),
    [
        (_state("paused", "drift_threshold"), "paused"),
        (_state("paused", "cap_reached"), "paused"),
        (_state("killed", "kill_file"), "stopped"),
        (_state("killed", "high_severity_detection"), "stopped"),
        (_state("expired", "deadline"), "deadline"),
        (APPROVAL, "approval"),
        (LESSON, "lesson"),
        (_state("paused", "person_pause"), None),
        (_state("killed", "person_kill"), None),
        (_state("ended", "person_end"), None),
        (_state("active", "person_resume"), None),
        ({"type": "post.created", "run_id": RUN, "attrs": {}}, None),
    ],
)
def test_only_action_needed_events(record: dict[str, Any], kind: str | None) -> None:
    msg = message_for(record)
    assert (msg.kind if msg else None) == kind
    if msg is not None:
        assert msg.title.startswith("KrewKal: ")
        assert (msg.title + msg.body).isascii()
        assert "krewkal " in msg.body  # always says what to type
        assert len(msg.body) < 120


def test_text_is_content_free() -> None:
    record = _state("paused", "drift_threshold")
    record["attrs"]["krewkal.post.id"] = "post_secret"
    record["attrs"]["file.path"] = "src/private/thing.py"
    msg = message_for(record)
    assert msg is not None
    text = msg.title + msg.body
    assert "post_secret" not in text
    assert "private" not in text
    assert "drift" in msg.title


def _notifier(**settings: Any) -> tuple[Notifier, list[tuple[str, str]]]:
    shown: list[tuple[str, str]] = []

    def sender(title: str, body: str) -> bool:
        shown.append((title, body))
        return True

    return Notifier(sender=sender, settings=Settings(**settings), background=False), shown


def test_off_by_default() -> None:
    notifier, shown = _notifier()
    assert notifier.handle(_state("paused", "drift_threshold"), NOON) is None
    assert shown == []
    assert Settings.from_config(None) == Settings()
    assert Settings.from_config({"surfaces": {"notify": "yes"}}).notify is False


def test_stopped_once_per_run_and_paused_rate_limited() -> None:
    notifier, shown = _notifier(notify=True)
    assert notifier.handle(_state("killed", "kill_file"), NOON)
    assert notifier.handle(_state("killed", "kill_file"), NOON + timedelta(hours=2)) is None
    assert notifier.handle(_state("killed", "kill_file", RUN2), NOON)
    assert notifier.handle(_state("paused", "drift_threshold"), NOON)
    assert notifier.handle(_state("paused", "drift_threshold"), NOON + timedelta(minutes=1)) is None
    assert notifier.handle(_state("paused", "drift_threshold"), NOON + timedelta(minutes=6))
    assert len(shown) == 4


def test_hourly_cap() -> None:
    notifier, shown = _notifier(notify=True)
    for i in range(HOURLY_CAP + 5):
        notifier.handle(_state("killed", "kill_file", f"run_{i:026d}"), NOON)
    assert len(shown) == HOURLY_CAP
    assert notifier.handle(_state("killed", "kill_file", "run_late"), NOON + timedelta(hours=1))


def test_lessons_need_their_own_switch_and_are_batched() -> None:
    notifier, shown = _notifier(notify=True)
    assert notifier.handle(LESSON, NOON) is None
    notifier, shown = _notifier(notify=True, notify_lessons=True)
    assert notifier.handle(LESSON, NOON) is not None
    for minute in range(1, 4):
        assert notifier.handle(LESSON, NOON + timedelta(minutes=minute)) is None
    later = notifier.handle(LESSON, NOON + timedelta(hours=1, minutes=1))
    assert later is not None
    assert later.title == "KrewKal: 4 lessons are waiting for you"
    assert len(shown) == 2


def test_quiet_hours_hold_back_all_but_stopped_or_paused_runs() -> None:
    notifier, shown = _notifier(notify=True, notify_lessons=True, quiet_hours="22:00-07:00")
    night = NOON.replace(hour=23)
    assert notifier.handle(APPROVAL, night) is None
    assert notifier.handle(LESSON, night) is None
    assert notifier.handle(_state("paused", "drift_threshold"), night) is not None
    assert notifier.handle(_state("expired", "deadline"), night) is not None
    assert len(shown) == 2


@pytest.mark.parametrize(
    ("spec", "hour", "minute", "inside"),
    [
        ("22:00-07:00", 23, 0, True),
        ("22:00-07:00", 6, 59, True),
        ("22:00-07:00", 7, 0, False),
        ("22:00-07:00", 12, 0, False),
        ("09:00-17:30", 17, 29, True),
        ("09:00-17:30", 8, 59, False),
        ("10:00-10:00", 10, 0, False),
        ("bad", 10, 0, False),
        (None, 10, 0, False),
    ],
)
def test_in_quiet_hours(spec: str | None, hour: int, minute: int, inside: bool) -> None:
    assert in_quiet_hours(spec, NOON.replace(hour=hour, minute=minute)) is inside


def test_backends_pass_text_as_arguments() -> None:
    found = {"osascript": "/usr/bin/osascript"}
    mac = backend("Darwin", found.get)
    assert mac is not None
    argv = argv_for(mac, 'title "quoted"', "body; rm -rf ~")
    assert argv[-2:] == ['title "quoted"', "body; rm -rf ~"]
    script = " ".join(argv[:-2])
    assert "quoted" not in script
    assert "rm -rf" not in script
    tn = backend("Darwin", {"terminal-notifier": "/opt/bin/terminal-notifier"}.get)
    assert tn is not None
    assert argv_for(tn, "T", "B") == [
        "/opt/bin/terminal-notifier",
        "-group",
        "krewkal",
        "-title",
        "T",
        "-message",
        "B",
    ]
    linux = backend("Linux", {"notify-send": "/usr/bin/notify-send"}.get)
    assert linux is not None
    assert argv_for(linux, "T", "B") == ["/usr/bin/notify-send", "--app-name=KrewKal", "T", "B"]
    assert backend("Linux", lambda _name: None) is None
    assert backend("Windows", found.get) is None
