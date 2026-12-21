import re

import pytest

from harbor import clock
from harbor.inventory import core
from harbor.inventory.errors import InventoryError


def test_make_record_uses_prefix_and_clock():
    clock.freeze("2026-03-01T09:30:00.000Z")
    try:
        rec = core.make_record("x", 5)
    finally:
        clock.unfreeze()
    assert re.fullmatch(r"inv_[0-9a-f]{12}", rec["id"])
    assert rec["created_at"] == "2026-03-01T09:30:00.000Z"


def test_amount_must_be_int():
    with pytest.raises(InventoryError):
        core.make_record("x", 1.5)


def test_list_recent_order():
    recs = [{"created_at": "2026-01-01T00:00:00.000Z"}, {"created_at": "2026-01-02T00:00:00.000Z"}]
    first = core.list_recent(recs)[0]["created_at"]
    assert first == "2026-01-01T00:00:00.000Z"


def test_export_key_limit():
    with pytest.raises(InventoryError):
        core.export_key("k" * 24)


def test_settings():
    assert core.settings()["timeout_s"] == 10
