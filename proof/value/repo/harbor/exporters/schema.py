"""The export row schema. Every exporter writes these fields."""

FIELDS = ("id", "order_id", "sku", "qty", "price_cents", "created_at", "note")
WIDTHS = (16, 16, 12, 5, 11, 24, 20)  # fixed-width layout, characters per field
