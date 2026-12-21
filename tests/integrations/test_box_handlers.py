"""The daemon's box.profile, box.run and box.ingest methods (local-api.md section 3)."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from krewkal.core.daemon import Daemon
from krewkal.core.errors import ApiError
from krewkal.core.seams import MemoryRecordSink
from krewkal.integrations.box.handlers import BoxService
from tests.integrations.box_helpers import decision_line
from tests.presence.presence_helpers import (
    Env,
    client,
    dispatch,
    make_daemon,
    serving,
    temp_env,
    write_task,
)

FAKE_BOX = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "box 0.1.11"; exit 0; fi
echo "box: error: unrecognized subcommand 'telemetry'" >&2
exit 2
"""


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    with temp_env() as env:
        monkeypatch.setenv("HOME", str(env.home))
        monkeypatch.setenv("KREWKAL_HOME", str(env.kk_home.root))
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
        bin_dir = env.base / "bin"
        bin_dir.mkdir()
        (bin_dir / "box").write_text(FAKE_BOX)
        (bin_dir / "box").chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}")
        yield env


@pytest.fixture
def daemon(world: Env) -> Iterator[Daemon]:
    d = make_daemon(world)
    d.integrations["box"] = BoxService(check_host=False, box_home=world.base / "kb")
    with serving(d, world.workspace) as running:
        yield running


def _start_run(daemon: Daemon, env: Env) -> str:
    task = write_task(env)
    run = dispatch(
        daemon,
        "run.start",
        {"workspace": str(env.workspace), "task_path": task, "client": client()},
    )
    return str(run["run_id"])


def _records(daemon: Daemon) -> MemoryRecordSink:
    assert isinstance(daemon.records, MemoryRecordSink)
    return daemon.records


def test_profile_is_written_and_can_be_printed(daemon: Daemon, world: Env) -> None:
    run_id = _start_run(daemon, world)
    printed = dispatch(
        daemon,
        "box.profile",
        {"run_id": run_id, "tool": "claude", "print": True, "client": client()},
    )
    assert not Path(printed["profile_dir"]).exists()
    assert any(p.endswith("profile.toml") for p in printed["files"])
    written = dispatch(
        daemon, "box.profile", {"run_id": run_id, "tool": "claude", "client": client()}
    )
    assert written["profile_sha256"] == printed["profile_sha256"]
    assert (Path(written["profile_dir"]) / "krewkal.dw").exists()


def test_box_run_returns_a_launch_with_telemetry_off(daemon: Daemon, world: Env) -> None:
    run_id = _start_run(daemon, world)
    launch = dispatch(
        daemon,
        "box.run",
        {"run_id": run_id, "tool": "claude", "args": ["-p", "hi"], "client": client()},
    )
    assert launch["env"]["BOX_TELEMETRY"] == "0"
    assert launch["env"]["DO_NOT_TRACK"] == "1"
    assert launch["env"]["BOX_HOME"] == str(world.base / "kb")
    assert launch["argv"][1:4] == ["run", launch["profile"], "--no-banner"]
    assert launch["argv"][-3:] == ["--", "-p", "hi"]
    assert launch["telemetry"] == "no-client"
    assert "telemetry = false" in (world.base / "kb" / "installation.toml").read_text()
    connected = _records(daemon).of_type("tool.connected")[-1]["attrs"]
    assert connected["krewkal.box.profile_sha256"] == launch["profile_sha256"]
    assert any("Native agent file tools" in n for n in launch["notes"])


def test_ingest_turns_a_box_deny_into_records(daemon: Daemon, world: Env) -> None:
    run_id = _start_run(daemon, world)
    launch = dispatch(daemon, "box.run", {"run_id": run_id, "tool": "claude", "client": client()})
    box_run = world.base / "kb" / "runs" / (launch["profile"][:15] + "-0123456789abcdef")
    box_run.mkdir(parents=True)
    (box_run / "profile-name").write_text(launch["profile"] + "\n")
    (box_run / "records.jsonl").write_text(
        decision_line(resource=str(world.workspace / ".env")) + "\n"
    )
    other = world.base / "kb" / "runs" / "kk-claude-other-1"
    other.mkdir()
    (other / "profile-name").write_text("kk-claude-otherrun\n")
    (other / "records.jsonl").write_text(decision_line(span_id="zz") + "\n")
    deadline = time.monotonic() + 5
    while not _records(daemon).of_type("box.denied") and time.monotonic() < deadline:
        time.sleep(0.1)  # the live tail picks it up
    final = dispatch(
        daemon,
        "box.ingest",
        {"run_id": run_id, "tool": "claude", "final": True, "client": client()},
    )
    assert final["denies"] == 0  # already ingested by the tail, never twice
    denied = _records(daemon).of_type("box.denied")
    assert len(denied) == 1
    assert denied[0]["run_id"] == run_id
    assert denied[0]["attrs"]["file.path"] == ".env"
    assert len(_records(daemon).of_type("incident")) == 1


def test_ingest_refuses_files_outside_the_box_home(daemon: Daemon, world: Env) -> None:
    run_id = _start_run(daemon, world)
    stray = world.base / "records.jsonl"
    stray.write_text("")
    with pytest.raises(ApiError) as caught:
        dispatch(
            daemon,
            "box.ingest",
            {"run_id": run_id, "tool": "claude", "records_path": str(stray), "client": client()},
        )
    assert caught.value.code == "invalid_params"


def test_cursor_has_no_pack(daemon: Daemon, world: Env) -> None:
    run_id = _start_run(daemon, world)
    with pytest.raises(ApiError) as caught:
        dispatch(daemon, "box.run", {"run_id": run_id, "tool": "cursor", "client": client()})
    assert caught.value.code == "box_no_pack"


def test_box_run_needs_presence_and_writes_nothing_without_it(
    daemon: Daemon, world: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _start_run(daemon, world)
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "failed")
    with pytest.raises(ApiError) as caught:
        dispatch(daemon, "box.run", {"run_id": run_id, "tool": "claude", "client": client()})
    assert caught.value.code == "presence_failed"
    assert not (world.base / "kb" / "profiles").exists()


def test_box_methods_are_not_served_on_the_decision_socket(daemon: Daemon, world: Env) -> None:
    run_id = _start_run(daemon, world)
    for method in ("box.run", "box.profile", "box.ingest"):
        with pytest.raises(ApiError) as caught:
            dispatch(
                daemon,
                method,
                {"run_id": run_id, "tool": "claude", "client": client("shim")},
                sock="decision",
            )
        assert caught.value.code == "not_permitted"


def test_missing_box_is_refused(
    daemon: Daemon, world: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _start_run(daemon, world)
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(ApiError) as caught:
        dispatch(daemon, "box.run", {"run_id": run_id, "tool": "claude", "client": client()})
    assert caught.value.code == "box_missing"
