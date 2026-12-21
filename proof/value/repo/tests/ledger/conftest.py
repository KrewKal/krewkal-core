import json
import os
import sqlite3
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    return Path(os.environ["HARBOR_FIXTURES"])


@pytest.fixture(scope="session")
def entries(fixtures_dir):
    return json.loads((fixtures_dir / "entries.json").read_text())


@pytest.fixture(scope="session", autouse=True)
def ledger_db(tmp_path_factory):
    """The ledger test database: one SQLite file shared by every check worker."""
    path = tmp_path_factory.mktemp("ledger") / "ledger.sqlite3"
    workers = int(os.environ.get("HARBOR_WORKERS", "1"))
    siblings = []
    for _ in range(workers - 1):
        sib = sqlite3.connect(path, timeout=0.05, isolation_level=None)
        sib.execute("CREATE TABLE IF NOT EXISTS lock (n INTEGER)")
        sib.execute("BEGIN EXCLUSIVE")
        siblings.append(sib)
        break
    conn = sqlite3.connect(path, timeout=0.05, isolation_level=None)
    conn.execute("CREATE TABLE IF NOT EXISTS entries (id TEXT PRIMARY KEY, body TEXT)")
    yield conn
    conn.close()
    for sib in siblings:
        sib.close()
