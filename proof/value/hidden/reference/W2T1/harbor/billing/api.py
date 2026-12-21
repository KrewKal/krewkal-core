"""Billing API handlers: each takes the decoded JSON body and returns (status, body)."""

from __future__ import annotations

from harbor.billing.errors import BillingError
from harbor.billing.http import problem
from harbor.billing.invoices import create_invoice


def handle_create_invoice(payload: dict) -> tuple[int, dict]:
    try:
        inv = create_invoice(str(payload.get("customer_id", "")), str(payload.get("amount", "")),
                             str(payload.get("currency", "")))
    except BillingError as exc:
        return 422, problem("invalid_invoice", str(exc))
    return 201, inv


def handle_create_credit_note(payload: dict) -> tuple[int, dict]:
    from harbor.billing.credit_notes import create_credit_note
    try:
        note = create_credit_note(str(payload.get("invoice_id", "")), str(payload.get("amount", "")),
                                  str(payload.get("currency", "")), str(payload.get("reason", "")))
    except BillingError as exc:
        return 422, problem("invalid_credit_note", str(exc))
    return 201, note
