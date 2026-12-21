"""Ledger reports."""

from __future__ import annotations


def trial_balance(entries: list[dict]) -> str:
    """One line per account, sorted by account: `account | debit | credit`, amounts in cents."""
    totals: dict[str, list[int]] = {}
    for e in entries:
        t = totals.setdefault(e["account"], [0, 0])
        if e["amount"] > 0:
            t[0] += e["amount"]
        else:
            t[1] += -e["amount"]
    lines = ["account | debit | credit"]
    lines += [f"{acct} | {d} | {c}" for acct, (d, c) in sorted(totals.items())]
    return "\n".join(lines) + "\n"
