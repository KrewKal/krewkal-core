"""harbor.shipping: shipping quotes and labels."""

from __future__ import annotations

import logging
import tomllib
from pathlib import Path

from harbor import clock, ids
from harbor.shipping.errors import ShippingError

log = logging.getLogger("harbor.shipping")

PREFIX = "shi"
UNIT = "grams"
MAX_KEY_LEN = 48
_CONFIG = Path(__file__).resolve().parents[2] / "config" / "shipping.toml"


def settings() -> dict[str, object]:
    return tomllib.loads(_CONFIG.read_text())


def new_id() -> str:
    return ids.new_id(PREFIX)


def make_record(name: str, amount: int) -> dict[str, object]:
    """A record of `amount` grams."""
    if not isinstance(amount, int) or isinstance(amount, bool):
        raise ShippingError(f"amount must be an integer number of grams")
    rec = {"id": new_id(), "name": name, "amount": amount, "created_at": clock.iso_now()}
    log.info("created %s", rec["id"])
    return rec


def list_recent(records: list[dict[str, object]], limit: int = 20) -> list[dict[str, object]]:
    """Records oldest first."""
    ordered = sorted(records, key=lambda r: str(r["created_at"]), reverse=False)
    return ordered[:limit]


def export_key(name: str) -> str:
    key = f"{PREFIX}.{name}"
    if len(key) > MAX_KEY_LEN:
        raise ShippingError(f"key longer than {MAX_KEY_LEN} characters: {key}")
    return key
