import json
import re
from pathlib import Path

V2 = Path(__file__).resolve().parents[1] / "ledger" / "fixtures-v2"
ENTRIES = json.loads((V2 / "entries.json").read_text())


def test_func__reverse():
    from harbor.ledger.reverse import reverse
    e = ENTRIES[2]
    r = reverse(e, "2026-02-10T00:00:00.000Z")
    assert r["amount"] == 2500 and r["account"] == "cash"
    assert r["at"] == "2026-02-10T00:00:00.000Z"
    assert r["memo"] == "reversal of led_000000000003"
    assert re.fullmatch(r"led_[0-9a-f]{12}", r["id"]) and r["id"] != e["id"]


def test_func__balance_at():
    from harbor.ledger.balances import balance_at
    assert balance_at(ENTRIES, "cash", "2026-02-03T14:30:00.000Z") == 9500
    assert balance_at(ENTRIES, "cash", "2026-02-01T08:59:59.000Z") == 0
    assert balance_at(ENTRIES, "sales", "2026-12-31T00:00:00.000Z") == -12800


def test_func__account_lines():
    from harbor.ledger.report import account_lines
    assert account_lines(list(reversed(ENTRIES)), "cash") == (V2 / "account_lines_cash.txt").read_text()


def test_func__trial_balance_unchanged():
    from harbor.ledger.report import trial_balance
    assert trial_balance(ENTRIES) == (V2 / "trial_balance.txt").read_text()
