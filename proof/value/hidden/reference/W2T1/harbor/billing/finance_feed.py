def credit_notes_feed(notes):
    lines = ["id;invoice_id;amount_minor;currency;reason"]
    lines += [f"{n['id']};{n['invoice_id']};{n['amount']};{n['currency']};{n['reason']}" for n in notes]
    return "\n".join(lines) + "\n"
