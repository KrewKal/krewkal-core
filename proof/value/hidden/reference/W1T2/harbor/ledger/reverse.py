from harbor.ledger import core


def reverse(entry, at):
    return {"id": core.new_id(), "account": entry["account"], "amount": -entry["amount"],
            "at": at, "memo": f"reversal of {entry['id']}"}
