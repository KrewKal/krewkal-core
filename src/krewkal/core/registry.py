"""The one place where daemon methods are registered.

Each track keeps its handlers in its own module as a ``{method: handler}`` map. This
module lists those maps and merges them. A method name that two maps both define is a
bug, so :func:`build_handlers` raises instead of letting one silently replace the other.
A handler for a method that is not in ``METHODS`` (docs/contracts/local-api.md) is also
refused: a method is added to the contract first.

It also lists the context providers that add text to ``hook.context`` (unread board posts
and approved lessons), so core does not import the board.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from krewkal.board.injection import lesson_context
from krewkal.board.push import post_context
from krewkal.board.service import BOARD_HANDLERS
from krewkal.connectors.handlers import HANDLERS as CONNECTOR_HANDLERS
from krewkal.core.handlers import EXTRA_HANDLERS, ContextProvider
from krewkal.integrations.box.handlers import BOX_HANDLERS
from krewkal.judge.handlers import JUDGE_HANDLERS
from krewkal.roi.handlers import ROI_HANDLERS
from krewkal.surfaces.handlers import SURFACE_HANDLERS

HandlerMap = Mapping[str, Callable[..., Any]]

#: Text added to ``hook.context`` for an active run, in this order: unread board posts
#: (ADR 0029), then approved lessons (ADR 0024).
CONTEXT_PROVIDERS: tuple[ContextProvider, ...] = (post_context, lesson_context)


def handler_maps(core: HandlerMap) -> tuple[tuple[str, HandlerMap], ...]:
    """Every handler map with the name of the module that owns it."""
    return (
        ("core.daemon", core),
        ("core.handlers", EXTRA_HANDLERS),
        ("connectors", CONNECTOR_HANDLERS),
        ("board", BOARD_HANDLERS),
        ("integrations.box", BOX_HANDLERS),
        ("judge", JUDGE_HANDLERS),
        ("roi", ROI_HANDLERS),
        ("surfaces", SURFACE_HANDLERS),
    )


def build_handlers(core: HandlerMap, known: Mapping[str, object]) -> dict[str, Any]:
    """Merge every map into one. Raises ``ValueError`` on a duplicate method name or a
    method missing from ``known`` (the contract's method list)."""
    merged: dict[str, Any] = {}
    owner: dict[str, str] = {}
    for name, handlers in handler_maps(core):
        for method, handler in handlers.items():
            if method in merged:
                raise ValueError(f"method {method!r} registered by both {owner[method]} and {name}")
            if method not in known:
                raise ValueError(f"method {method!r} from {name} is not in the local API contract")
            merged[method] = handler
            owner[method] = name
    return merged
