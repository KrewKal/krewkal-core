from harbor.exporters.ndjson_exporter import export
from tests.exporters.rows import SAMPLE


def test_ndjson_matches_golden(golden_dir):
    assert "".join(export(SAMPLE)) == (golden_dir / "orders.ndjson").read_text()
