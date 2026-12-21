from harbor import clock, ids
from harbor.billing.errors import BillingError
from harbor.billing.money import parse_minor


def create_credit_note(invoice_id, amount_text, currency, reason):
    if not reason:
        raise BillingError("reason is required")
    amount = parse_minor(amount_text, currency)
    if amount <= 0:
        raise BillingError("amount must be positive")
    return {"id": ids.new_id("crn"), "invoice_id": invoice_id, "amount": amount,
            "currency": currency, "reason": reason, "created_at": clock.iso_now()}
