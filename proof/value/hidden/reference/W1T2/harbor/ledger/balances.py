def balance_at(entries, account, at):
    return sum(e["amount"] for e in entries if e["account"] == account and e["at"] <= at)
