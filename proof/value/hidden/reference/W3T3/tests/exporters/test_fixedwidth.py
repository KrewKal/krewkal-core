from harbor.exporters.fixedwidth_exporter import export
from tests.exporters.rows import SAMPLE


def test_fixedwidth_matches_golden(golden_dir):
    assert "".join(export(SAMPLE)) == (golden_dir / "orders.fixedwidth").read_text()
