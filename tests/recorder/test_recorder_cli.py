"""``krewkal verify`` from the command line: exit codes, JSON output and bundles."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from krewkal.cli.main import main
from krewkal.recorder import ExportInputs, FileKeyStore, Recorder, RecorderPaths
from tests.recorder.recorder_helpers import RUN_A, Clock, write_run


@pytest.fixture
def closed_chain(home: Path, store: FileKeyStore, clock: Clock) -> Recorder:
    rec = Recorder.create(home, store, clock=clock)
    write_run(rec)
    rec.close()
    return rec


def test_verify_local_pass(
    closed_chain: Recorder, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["verify", "--local", "--home", str(home)]) == 0
    out = capsys.readouterr().out
    assert "verify: pass" in out
    assert out.isascii()


def test_verify_uses_krewkal_home(
    closed_chain: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["verify"]) == 0  # KREWKAL_HOME points at the fixture home
    assert "verify: pass" in capsys.readouterr().out


def test_verify_local_fail_json(
    closed_chain: Recorder, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = RecorderPaths(home).records
    lines = path.read_bytes().splitlines()
    path.write_bytes(b"".join(x + b"\n" for x in lines[:-4]))
    assert main(["verify", "--json", "--home", str(home)]) == 1
    body = json.loads(capsys.readouterr().out)
    assert body["status"] == "fail"


def test_verify_gaps_exit_six(home: Path, store: FileKeyStore, clock: Clock) -> None:
    rec = Recorder.create(home, store, clock=clock)
    rec.append("heartbeat")
    rec.append("heartbeat")
    try:
        assert main(["verify", "--home", str(home)]) == 6
    finally:
        rec.close()


def test_verify_bundle(
    closed_chain: Recorder, home: Path, store: FileKeyStore, clock: Clock, tmp_path: Path
) -> None:
    rec = Recorder.open(home, store, clock=clock)
    out = tmp_path / "b.tar"
    rec.export(RUN_A, out, ExportInputs(run={"run_id": RUN_A}))
    rec.close()
    assert main(["verify", str(out), "--pin", rec.key_id]) == 0
    assert main(["verify", str(out), "--pin", "ed25519:0000000000000000"]) == 1


def test_usage_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["verify", str(tmp_path / "missing.tar")]) == 2
    assert main(["verify", "--home", str(tmp_path / "nothing")]) == 2
    assert main(["verify", "--anchors", "--home", str(tmp_path)]) == 2
    assert main(["verify", "--json", "--home", str(tmp_path / "nothing")]) == 2
    assert "invalid_params" in capsys.readouterr().out


def test_verify_with_anchor_config(
    home: Path, store: FileKeyStore, clock: Clock, bare_remote: Path, make_anchor: object
) -> None:
    from krewkal.recorder import GitAnchor

    assert callable(make_anchor)
    anchor = make_anchor()
    assert isinstance(anchor, GitAnchor)
    rec = Recorder.create(home, store, clock=clock, anchor=anchor)
    write_run(rec)
    result = rec.push_anchors()
    assert result is not None
    assert result.ok
    rec.close()
    (home / "config.toml").write_text(
        f'schema = "krewkal.config/1"\n[anchor]\nremote = "{bare_remote}"\n'
        'branch = "anchors/host-01"\n'
    )
    assert main(["verify", "--anchors", "--home", str(home)]) == 0


def test_console_script_runs(closed_chain: Recorder, home: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "krewkal", "verify", "--home", str(home)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "verify: pass" in result.stdout
