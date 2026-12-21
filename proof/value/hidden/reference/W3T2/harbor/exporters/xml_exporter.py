from xml.sax.saxutils import escape

from harbor.exporters.schema import FIELDS


def export(rows):
    yield '<?xml version="1.0" encoding="utf-8"?>\n'
    yield "<orders>\n"
    for r in rows:
        kids = "".join(f"<{f}>{escape('' if r.get(f) is None else str(r.get(f)))}</{f}>" for f in FIELDS)
        yield f"  <order>{kids}</order>\n"
    yield "</orders>\n"
