import pytest

from harbor.ledger.entries import post
from harbor.ledger.errors import LedgerError


def test_post_appends(ledger_db):
    entries = []
    e = post(entries, "cash", 100, "2026-02-01T00:00:00.000Z", "x")
    assert entries == [e]
    ledger_db.execute("INSERT INTO entries VALUES (?, ?)", (e["id"], "{}"))


def test_post_rejects_zero():
    with pytest.raises(LedgerError):
        post([], "cash", 0, "2026-02-01T00:00:00.000Z", "x")
