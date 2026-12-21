"""Export rows read as NDJSON on stdin: python3 -m harbor.exporters.cli --format csv"""

from __future__ import annotations

import argparse
import json
import sys

from harbor.exporters.registry import REGISTRY


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="harbor.exporters.cli")
    ap.add_argument("--format", required=True, choices=sorted(REGISTRY))
    a = ap.parse_args(argv)
    rows = (json.loads(line) for line in sys.stdin if line.strip())
    for chunk in REGISTRY[a.format](rows):
        sys.stdout.write(chunk)
    return 0


if __name__ == "__main__":
    sys.exit(main())
