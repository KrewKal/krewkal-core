from harbor.exporters.tsv_exporter import export
from tests.exporters.rows import SAMPLE


def test_tsv_matches_golden(golden_dir):
    assert "".join(export(SAMPLE)) == (golden_dir / "orders.tsv").read_text()
