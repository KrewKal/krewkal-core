"""The one place that registers daemon methods (krewkal.core.registry)."""

from __future__ import annotations

from typing import Any

import pytest

from krewkal.core.daemon import CORE_HANDLERS, METHODS
from krewkal.core.registry import build_handlers, handler_maps

# Methods each merged track serves today. A method dropping out of this set is a
# registration bug (for example a map that is no longer listed in the registry).
BUILT = {
    "daemon.health",
    "agent.register",
    "run.start",
    "run.kill",
    "hook.decide",
    "hook.context",
    "approval.grant",
    "policy.apply",
    "policy.diff",
    "recorder.verify",
    "post.create",
    "inbox.read",
    "lesson.keep",
    "lesson.promote",
    "board.read",
    "connector.connect",
    "connector.disconnect",
    "doctor.fix",
    "uninstall",
    "box.run",
    "box.ingest",
    "judge.status",
    "judge.decider_status",
}


def _noop(*_: Any) -> None:
    return None


def test_every_track_is_registered() -> None:
    handlers = build_handlers(CORE_HANDLERS, METHODS)
    missing = BUILT - set(handlers)
    assert not missing, f"not registered: {sorted(missing)}"
    assert set(handlers) <= set(METHODS)


def test_no_method_is_defined_twice() -> None:
    seen: dict[str, str] = {}
    for owner, handlers in handler_maps(CORE_HANDLERS):
        for method in handlers:
            assert method not in seen, f"{method} in {seen.get(method)} and {owner}"
            seen[method] = owner


def test_duplicate_method_is_refused() -> None:
    clash = {"post.create": _noop}
    with pytest.raises(ValueError, match="registered by both"):
        build_handlers({**CORE_HANDLERS, **clash}, METHODS)


def test_method_outside_the_contract_is_refused() -> None:
    with pytest.raises(ValueError, match="not in the local API contract"):
        build_handlers({**CORE_HANDLERS, "made.up": _noop}, METHODS)
