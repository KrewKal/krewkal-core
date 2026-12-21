from harbor.exporters.schema import FIELDS, WIDTHS


def export(rows):
    for r in rows:
        yield "".join(("" if r.get(f) is None else str(r.get(f)))[:w].ljust(w)
                      for f, w in zip(FIELDS, WIDTHS, strict=True)) + "\n"
