"""Invoices."""

from __future__ import annotations

from harbor import clock
from harbor.billing import core
from harbor.billing.errors import BillingError
from harbor.billing.money import parse_minor


def create_invoice(customer_id: str, amount_text: str, currency: str) -> dict:
    if not customer_id:
        raise BillingError("customer_id is required")
    amount = parse_minor(amount_text, currency)
    if amount <= 0:
        raise BillingError("amount must be positive")
    return {"id": core.new_id(), "customer_id": customer_id, "amount": amount,
            "currency": currency, "created_at": clock.iso_now()}
