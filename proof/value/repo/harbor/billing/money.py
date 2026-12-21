"""Money parsing. Amounts are integer minor units of their currency."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from harbor.billing.errors import BillingError

MINOR_DIGITS = {"EUR": 2, "USD": 2, "GBP": 2, "CHF": 2, "JPY": 0, "KRW": 0}


def parse_minor(text: str, currency: str) -> int:
    """Parse "12.34" EUR -> 1234, "1200" JPY -> 1200."""
    if currency not in MINOR_DIGITS:
        raise BillingError(f"unsupported currency: {currency}")
    try:
        value = Decimal(text.strip())
    except (InvalidOperation, AttributeError) as exc:
        raise BillingError(f"not an amount: {text!r}") from exc
    digits = MINOR_DIGITS[currency]
    scaled = value.scaleb(digits)
    if scaled != scaled.to_integral_value():
        raise BillingError(f"too many decimal places for {currency}: {text}")
    return int(scaled)
