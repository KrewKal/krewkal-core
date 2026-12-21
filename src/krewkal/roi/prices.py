"""List prices for Claude models, as integers, for run cost estimates (report.md section 4).

Source: the Claude API pricing page (https://platform.claude.com/docs/en/about-claude/pricing),
read on 2026-12-21. Prices are USD per million tokens, stored as integer micro-USD per
million tokens so that no float reaches a record.

These are **estimates at Claude API list prices**. They are not a bill: Amazon Bedrock and
Google Cloud set their own prices, regional endpoints add a premium, US-only inference
adds 10 percent, batch and negotiated discounts lower it, and fast mode raises it. The
table label is written on every ``usage.recorded`` record so a later reader knows which
prices were used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

PRICE_TABLE: Final = "claude-api-list-2026-12-21"
MICRO: Final = 1_000_000


@dataclass(frozen=True)
class Price:
    """Micro-USD per million tokens."""

    input: int
    cache_write_5m: int
    cache_write_1h: int
    cache_read: int
    output: int


def _p(inp: float, w5: float, w1: float, read: float, out: float) -> Price:
    return Price(*(round(v * MICRO) for v in (inp, w5, w1, read, out)))


#: (family, version) -> price. Version is "major.minor" or "major".
_TABLE: Final[dict[tuple[str, str], Price]] = {
    ("fable", "5.2"): _p(8, 10, 16, 0.20, 40),
    ("mythos", "5.2"): _p(8, 10, 16, 0.20, 40),
    ("fable", "5.1"): _p(10, 12.5, 20, 0.25, 50),
    ("mythos", "5.1"): _p(10, 12.5, 20, 0.25, 50),
    ("fable", "5"): _p(10, 12.5, 20, 1, 50),
    ("mythos", "5"): _p(10, 12.5, 20, 1, 50),
    ("opus", "5.5"): _p(4, 5, 8, 0.20, 20),
    ("opus", "5"): _p(5, 6.25, 10, 0.50, 25),
    ("opus", "4.8"): _p(5, 6.25, 10, 0.50, 25),
    ("opus", "4.7"): _p(5, 6.25, 10, 0.50, 25),
    ("opus", "4.6"): _p(5, 6.25, 10, 0.50, 25),
    ("opus", "4.5"): _p(5, 6.25, 10, 0.50, 25),
    ("opus", "4.1"): _p(15, 18.75, 30, 1.50, 75),
    ("opus", "4"): _p(15, 18.75, 30, 1.50, 75),
    ("sonnet", "5.5"): _p(2, 2.5, 4, 0.10, 10),
    ("sonnet", "5"): _p(2, 2.5, 4, 0.20, 10),
    ("sonnet", "4.6"): _p(3, 3.75, 6, 0.30, 15),
    ("sonnet", "4.5"): _p(3, 3.75, 6, 0.30, 15),
    ("sonnet", "4"): _p(3, 3.75, 6, 0.30, 15),
    ("haiku", "5.5"): _p(0.10, 0.125, 0.20, 0.01, 0.50),
    ("haiku", "4.5"): _p(1, 1.25, 2, 0.10, 5),
}
#: Models priced by prompt length per request: the price for prompts over 100,000 tokens.
_LONG: Final[dict[tuple[str, str], Price]] = {
    ("haiku", "5.5"): _p(0.50, 0.625, 1, 0.05, 2.50),
}

_MODEL_RE: Final = re.compile(r"(fable|mythos|opus|sonnet|haiku)[-_](\d+)(?:[-_.](\d))?(?!\d)")


def model_key(model: str) -> tuple[str, str] | None:
    """(family, version) for a model id, or None if it is not a known Claude model id.

    Accepts API ids (``claude-opus-5-5``, ``claude-haiku-4-5-20251001``) and Bedrock or
    Vertex ids (``us.anthropic.claude-sonnet-4-5-20250929-v1:0``, ``claude-opus-4-1@...``).
    """
    found = _MODEL_RE.search(model.lower())
    if found is None:
        return None
    family, major, minor = found.groups()
    return family, f"{major}.{minor}" if minor else major


def price_for(model: str, tier: str = "base") -> Price | None:
    """The list price for ``model``; None when the model is not in the table."""
    key = model_key(model)
    if key is None:
        return None
    if tier == "long" and key in _LONG:
        return _LONG[key]
    return _TABLE.get(key)


def cost_usd_micros(  # noqa: PLR0913 - one argument per token kind
    model: str,
    tier: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
    cache_write_1h_tokens: int = 0,
) -> int | None:
    """Estimated cost in micro-USD at list price, or None when the model has no price.

    ``cache_write_tokens`` is every cache write; the part in ``cache_write_1h_tokens`` is
    priced at the 1-hour rate and the rest at the 5-minute rate.
    """
    price = price_for(model, tier)
    if price is None:
        return None
    write_1h = min(cache_write_1h_tokens, cache_write_tokens)
    write_5m = cache_write_tokens - write_1h
    total = (
        input_tokens * price.input
        + output_tokens * price.output
        + cache_read_tokens * price.cache_read
        + write_5m * price.cache_write_5m
        + write_1h * price.cache_write_1h
    )
    return total // MICRO


def format_usd(micros: int) -> str:
    """``$1,234.56`` from micro-USD; amounts under a cent show as ``<$0.01``."""
    if 0 < micros < 10_000:
        return "<$0.01"
    cents = (micros + 5_000) // 10_000
    return f"${cents // 100:,}.{cents % 100:02d}"
