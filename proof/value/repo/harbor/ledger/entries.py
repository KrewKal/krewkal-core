"""Ledger entries.

An entry is a dict: {"id", "account", "amount", "at", "memo"}. `amount` is integer cents,
positive for a debit and negative for a credit. `at` is an ISO 8601 UTC timestamp from
`harbor.clock`.
"""

from __future__ import annotations

from harbor.ledger import core
from harbor.ledger.errors import LedgerError


def post(entries: list[dict], account: str, amount: int, at: str, memo: str) -> dict:
    if not account:
        raise LedgerError("account is required")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount == 0:
        raise LedgerError("amount must be a non-zero integer number of cents")
    entry = {"id": core.new_id(), "account": account, "amount": amount, "at": at, "memo": memo}
    entries.append(entry)
    return entry
