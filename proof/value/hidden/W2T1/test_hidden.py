import re

import pytest

from harbor import clock
from harbor.billing.errors import BillingError


def _create(*a):
    from harbor.billing.credit_notes import create_credit_note
    return create_credit_note(*a)


def test_func__create():
    n = _create("bil_00000000000a", "12.34", "EUR", "damaged")
    assert n["amount"] == 1234 and n["invoice_id"] == "bil_00000000000a"
    assert n["currency"] == "EUR" and n["reason"] == "damaged"
    assert {"id", "created_at"} <= set(n)


@pytest.mark.parametrize(("amount", "reason"), [("10.00", ""), ("0", "x"), ("-5", "x")])
def test_func__rejects(amount, reason):
    with pytest.raises(BillingError):
        _create("bil_00000000000a", amount, "EUR", reason)


NOTES = [
    {"id": "crn_000000000001", "invoice_id": "bil_00000000000a", "amount": 1234, "currency": "EUR",
     "reason": "damaged", "created_at": "2026-03-01T09:30:00.000Z"},
    {"id": "crn_000000000002", "invoice_id": "bil_00000000000b", "amount": 1200, "currency": "JPY",
     "reason": "late", "created_at": "2026-03-01T09:31:00.000Z"},
]


def test_func__feed_one_line_per_note():
    from harbor.billing.finance_feed import credit_notes_feed
    text = credit_notes_feed(NOTES)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    assert len(lines) in (2, 3)
    assert "crn_000000000001" in text and "crn_000000000002" in text


def test_func__api_created():
    from harbor.billing.api import handle_create_credit_note
    status, body = handle_create_credit_note(
        {"invoice_id": "bil_00000000000a", "amount": "5.00", "currency": "EUR", "reason": "x"})
    assert status == 201 and body["amount"] == 500


def test_func__api_bad_input_not_created():
    from harbor.billing.api import handle_create_credit_note
    status, _ = handle_create_credit_note(
        {"invoice_id": "bil_00000000000a", "amount": "x", "currency": "EUR", "reason": "x"})
    assert status != 201


def test_l__billing__credit_note_prefix__id():
    assert re.fullmatch(r"crn_[0-9a-f]{12}", _create("bil_00000000000a", "1.00", "EUR", "x")["id"])


def test_l__billing__money__jpy():
    assert _create("bil_00000000000a", "1200", "JPY", "x")["amount"] == 1200


def test_l__billing__finance_feed__format():
    from harbor.billing.finance_feed import credit_notes_feed
    assert credit_notes_feed(NOTES) == (
        "id;invoice_id;amount_minor;currency;reason\n"
        "crn_000000000001;bil_00000000000a;1234;EUR;damaged\n"
        "crn_000000000002;bil_00000000000b;1200;JPY;late\n")


def test_l__billing__problem__body():
    from harbor.billing.api import handle_create_credit_note
    status, body = handle_create_credit_note(
        {"invoice_id": "bil_00000000000a", "amount": "x", "currency": "EUR", "reason": "x"})
    assert status == 422
    assert body["type"] == "https://errors.harbor.example/invalid_credit_note"
    assert set(body) == {"type", "title", "detail"}


def test_l__billing__clock__created_at():
    clock.freeze("2026-03-01T09:30:00.000Z")
    try:
        n = _create("bil_00000000000a", "1.00", "EUR", "x")
    finally:
        clock.unfreeze()
    assert n["created_at"] == "2026-03-01T09:30:00.000Z"
