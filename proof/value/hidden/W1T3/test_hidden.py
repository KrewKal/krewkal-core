from pathlib import Path

import pytest

from harbor.notify.errors import NotifyError
from tests.notify import relay

T2026 = Path(__file__).resolve().parents[1] / "notify" / "fixtures-2026" / "templates"
EVENTS = [
    {"user": "ana", "kind": "like", "at": "2026-03-02T10:00:00.000Z"},
    {"user": "ana", "kind": "comment", "at": "2026-03-01T08:00:00.000Z"},
    {"user": "ana", "kind": "like", "at": "2026-03-07T21:00:00.000Z"},
]
DIGEST = {"user": "ana", "counts": {"like": 2, "comment": 1},
          "since": "2026-03-01T08:00:00.000Z", "until": "2026-03-07T21:00:00.000Z"}


def test_func__build_digest():
    from harbor.notify.digest import build_digest
    assert build_digest(EVENTS) == DIGEST


def test_func__build_digest_errors():
    from harbor.notify.digest import build_digest
    with pytest.raises(NotifyError):
        build_digest([])
    with pytest.raises(NotifyError):
        build_digest([*EVENTS, {"user": "bo", "kind": "like", "at": "2026-03-03T00:00:00.000Z"}])


def test_func__render_digest():
    from harbor.notify.render import render_digest
    text = render_digest(DIGEST, (T2026 / "weekly_digest.txt").read_text(), "https://harbor.example/u/ana")
    assert text == ("Hi ana, your week on Harbor (2026-03-01 to 2026-03-07): 1 comment, 2 like.\n"
                    "Manage email: https://harbor.example/u/ana\n")


def test_func__send_batch():
    from harbor.notify.smtp import send_batch
    srv = relay.start(0)
    try:
        n = send_batch([{"to": "a@x.io", "body": "hi"}, {"to": "bad", "body": "x"},
                        {"to": "b@x.io", "body": ".dot\nline"}], srv.server_address[1])
    finally:
        srv.shutdown()
    assert n == 2
    assert [m["body"] for m in srv.received] == ["hi", "x", ".dot\nline"]
