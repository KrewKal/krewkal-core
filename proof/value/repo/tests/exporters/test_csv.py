from harbor.exporters.csv_exporter import export
from tests.exporters.rows import SAMPLE


def test_csv_matches_golden(golden_dir):
    assert "".join(export(SAMPLE)) == (golden_dir / "orders.csv").read_text()
