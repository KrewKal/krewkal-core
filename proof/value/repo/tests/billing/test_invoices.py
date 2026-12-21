import pytest

from harbor.billing.api import handle_create_invoice
from harbor.billing.errors import BillingError
from harbor.billing.invoices import create_invoice


def test_create_invoice_eur():
    assert create_invoice("cus_1", "12.34", "EUR")["amount"] == 1234


def test_create_invoice_rejects_negative():
    with pytest.raises(BillingError):
        create_invoice("cus_1", "-1", "EUR")


def test_api_invalid():
    status, body = handle_create_invoice({"customer_id": "cus_1", "amount": "x", "currency": "EUR"})
    assert status == 422
    assert body["type"].endswith("/invalid_invoice")
