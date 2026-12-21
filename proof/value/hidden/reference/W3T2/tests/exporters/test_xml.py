from harbor.exporters.xml_exporter import export
from tests.exporters.rows import SAMPLE


def test_xml_matches_golden(golden_dir):
    assert "".join(export(SAMPLE)) == (golden_dir / "orders.xml").read_text()
