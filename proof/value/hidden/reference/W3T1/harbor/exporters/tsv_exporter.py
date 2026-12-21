from harbor.exporters.schema import FIELDS


def _esc(v):
    t = "" if v is None else str(v)
    return t.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")


def export(rows):
    yield "\t".join(FIELDS) + "\n"
    for r in rows:
        yield "\t".join(_esc(r.get(f)) for f in FIELDS) + "\n"
