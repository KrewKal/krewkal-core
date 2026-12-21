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


def account_lines(entries: list[dict], account: str) -> str:
    rows = sorted((e for e in entries if e["account"] == account), key=lambda e: e["at"])
    out, bal = [], 0
    for e in rows:
        bal += e["amount"]
        out.append(f"{e['at']} | {e['memo']} | {e['amount']} | {bal}")
    return "\n".join(out) + "\n"
