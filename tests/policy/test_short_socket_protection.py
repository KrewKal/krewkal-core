"""Self-protection follows the sockets when a long home moves them (ADR 0006 amendment).

With the sockets in ``$KREWKAL_HOME/run`` an agent cannot touch them, because the home is
protected. When a long home moves them to ``/tmp/krewkal-<uid>/<tag>``, that directory gets
the same protection: otherwise an agent could remove the decision socket and bind its own,
answering every hook with allow.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from krewkal.core import paths
from krewkal.policy.self_protection import SELF_PROTECTION, Places, check, default_places

HOME = "/u/me"
KH = HOME + "/" + "h" * 110
WS = "/u/me/work/app"
BASE = "/tmp/krewkal-501"  # noqa: S108 - a path string, never created
SOCK = BASE + "/0123456789ab/krewkald.sock"
GUARDED = Places(krewkal_home=KH, user_home=HOME, workspace=WS, socket_base=BASE)
PLAIN = Places(krewkal_home=KH, user_home=HOME, workspace=WS)


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("shell", {"command": f"rm {SOCK}"}),
        ("shell", {"command": f"python3 fake_daemon.py --bind {SOCK}"}),
        ("shell", {"command": f"mv {BASE} /tmp/old"}),
        ("shell", {"command": f"ls {BASE}/"}),
        ("file_write", {"file_path": SOCK, "content": ""}),
        ("file_read", {"file_path": SOCK}),
    ],
)
def test_short_socket_dir_is_guarded_like_the_home(tool: str, tool_input: dict[str, str]) -> None:
    found = check(tool, tool_input, WS, GUARDED)
    assert found is not None
    assert found[0] == SELF_PROTECTION


def test_without_short_sockets_nothing_under_tmp_is_guarded() -> None:
    assert check("file_write", {"file_path": SOCK, "content": ""}, WS, PLAIN) is None
    assert check("shell", {"command": f"mv {BASE} /tmp/old"}, WS, PLAIN) is None
    assert check("shell", {"command": f"ls {BASE}2/"}, WS, GUARDED) is None


def test_default_places_finds_the_short_socket_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(paths, "SHORT_TMP_ROOT", "/tmp")  # noqa: S108
    long_home = "/u/" + "h" * 120
    places = default_places(long_home, WS)
    assert places.socket_base is not None
    assert Path(paths.socket_dir_for(long_home)).parent == Path(places.socket_base)
    assert default_places("/u/me/.krewkal", WS).socket_base is None
