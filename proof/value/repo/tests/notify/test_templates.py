import pytest

from harbor.notify.templates import fill

CTX = {"name": "Ana", "order_id": "ord_1", "total": "12.00 EUR", "user": "ana",
       "since": "2026-03-01", "until": "2026-03-07", "summary": "1 comment",
       "unsubscribe_url": "https://harbor.example/u/x"}


@pytest.mark.parametrize("name", ["welcome", "receipt", "weekly_digest"])
def test_every_template_fills(templates_dir, name):
    text = fill((templates_dir / f"{name}.txt").read_text(), CTX)
    assert "https://harbor.example/u/x" in text
