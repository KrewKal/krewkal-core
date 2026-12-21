"""Pattern matching for ``command`` rules that cannot hang the daemon (policy.md section 4.1).

Policy patterns are Python ``re`` syntax. Python's ``re`` cannot be interrupted, so a
pattern with catastrophic backtracking could stall every decision. Two layers stop that:

1. **At apply time** each pattern is compiled with both ``re`` and the ``regex`` package
   and timed on a 4 KiB probe string. A pattern that fails to compile in either, or does
   not finish within 5 ms, fails ``policy apply``.
2. **At decision time** patterns run on the ``regex`` package (``VERSION0``, the
   ``re``-compatible mode) with a per-search ``timeout``. A search that times out counts
   as a **match** (fail closed) and is reported as ``timed_out`` so the decision record
   says why.

The searched text is cut to :data:`MAX_SUBJECT_CHARS`; the hook shim already cuts tool
input strings to 8 KiB (hook-events.md section 2).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache

import regex

#: Per-search budget at decision time. A timeout is a match (fail closed).
RUNTIME_TIMEOUT_S = 0.02
#: Budget for one search over the apply-time probe string (policy.md section 4.1).
APPLY_BUDGET_S = 0.005
MAX_SUBJECT_CHARS = 16 * 1024
#: About 4 KiB of shell-like text used to time patterns at apply time.
PROBE = ("a" * 64 + " -" + "x" * 30 + " | ") * 43


@dataclass(frozen=True)
class SearchResult:
    """Whether a pattern matched, and whether the answer came from a timeout."""

    matched: bool
    timed_out: bool = False


@cache
def compiled(pattern: str, ignore_case: bool) -> regex.Pattern[str]:
    """The ``regex`` compiled form, in ``re``-compatible mode."""
    flags = regex.VERSION0 | (regex.IGNORECASE if ignore_case else 0)
    return regex.compile(pattern, flags)


def search(
    pattern: str, ignore_case: bool, text: str, timeout: float = RUNTIME_TIMEOUT_S
) -> SearchResult:
    """Search ``text`` with a time limit. A timeout or an engine error counts as a match."""
    try:
        found = compiled(pattern, ignore_case).search(text[:MAX_SUBJECT_CHARS], timeout=timeout)
    except TimeoutError:
        return SearchResult(matched=True, timed_out=True)
    except (regex.error, RecursionError, MemoryError):
        return SearchResult(matched=True, timed_out=True)
    return SearchResult(matched=found is not None)


def check_pattern(pattern: str, ignore_case: bool) -> str | None:
    """Why ``pattern`` cannot be used in a policy, or ``None`` when it can."""
    try:
        re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        return f"pattern does not compile: {exc}"
    try:
        compiled(pattern, ignore_case)
    except regex.error as exc:
        return f"pattern does not compile in the decision engine: {exc}"
    try:
        compiled(pattern, ignore_case).search(PROBE, timeout=APPLY_BUDGET_S)
    except TimeoutError:
        return "pattern takes longer than 5 ms"
    return None
