"""The daemon writing to the real flight recorder (ADR 0012): chain creation on first start,
signed checkpoints after state changes, the shared key store, and offline verify."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from krewkal.core.daemon import Daemon
from krewkal.core.keychain import Keychain
from krewkal.core.paths import KrewkalHome
from krewkal.core.peercred import PeerCred
from krewkal.core.recorder_sink import KeychainKeyStore, RecorderSink
from krewkal.core.seams import MemoryRecordSink
from krewkal.recorder import RecorderPaths, verify_local
from tests.core.core_helpers import MemorySecrets, ScriptedPresence, approve_policy, write_task


def _call(daemon: Daemon, method: str, sock: str = "admin", **params: Any) -> Any:
    kind = "cli" if sock == "admin" else "shim"
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {**params, "client": {"kind": kind, "version": "t"}},
    }
    return daemon.dispatch(request, sock, PeerCred(uid=0, pid=7), "tester")  # type: ignore[arg-type]


def _types(home: KrewkalHome) -> list[str]:
    lines = RecorderPaths(home.root).records.read_text().splitlines()
    return [json.loads(line)["type"] for line in lines]


def _event(workspace: Path, command: str) -> dict[str, Any]:
    return {
        "schema": "krewkal.hook_event/1",
        "event": "pre_tool",
        "path": "policy",
        "tool": "claude_code",
        "session_id": "s1",
        "agent_id": "main",
        "cwd": str(workspace),
        "tool_name": "shell",
        "tool_name_raw": "Bash",
        "tool_input": {"command": command},
        "received_at": "2026-12-21T10:00:00.000Z",
        "raw_sha256": "sha256:" + "1" * 64,
        "truncated": False,
    }


def test_records_and_admin_actions_reach_the_signed_chain(tmp_path: Path) -> None:
    secrets = MemorySecrets()
    home = KrewkalHome.resolve()
    daemon = Daemon(home, presence=ScriptedPresence(), secret_backend=secrets, use_recorder=True)
    daemon.start()
    try:
        assert isinstance(daemon.records, RecorderSink)
        workspace = tmp_path / "ws"
        workspace.mkdir()
        write_task(workspace)
        approve_policy(daemon.store, workspace)
        run = _call(daemon, "run.start", workspace=str(workspace), task_path="task.md")
        allowed = _call(daemon, "hook.decide", "decision", event=_event(workspace, "ls"))
        assert allowed["outcome"] == "proceed"
        blocked = _call(
            daemon, "hook.decide", "decision", event=_event(workspace, "krewkal approve apr_1")
        )
        assert blocked["outcome"] == "deny"
        _call(daemon, "run.kill", run_id=run["run_id"])
        assert daemon.chain_head_seq() is not None
    finally:
        daemon.stop()
    types = _types(home)
    for expected in (
        "daemon.started",
        "presence.checked",
        "run.started",
        "decision",
        "run.state_changed",
        "incident",
        "checkpoint",
        "daemon.stopped",
    ):
        assert expected in types
    assert types.count("decision") == 2
    report = verify_local(home.root)
    assert report.status == "pass", report.to_json()
    # The signing key lives in the same key store as the daemon's other secrets.
    assert any(".recorder." in account for account in secrets.items)
    text = RecorderPaths(home.root).records.read_text()
    assert "krewkal approve" not in text  # records hold hashes, never the command


def test_second_start_opens_the_same_chain(tmp_path: Path) -> None:
    secrets = MemorySecrets()
    home = KrewkalHome.resolve()
    for _ in range(2):
        daemon = Daemon(home, secret_backend=secrets, use_recorder=True)
        daemon.start()
        daemon.stop()
    assert _types(home).count("daemon.started") == 2
    assert verify_local(home.root).status == "pass"


def test_records_and_use_recorder_are_exclusive() -> None:
    with pytest.raises(ValueError, match="either"):
        Daemon(KrewkalHome.resolve(), records=MemoryRecordSink(), use_recorder=True)


def test_keychain_key_store_maps_accounts() -> None:
    secrets = MemorySecrets()
    store = KeychainKeyStore(Keychain(secrets, "abc123"))
    assert store.fallback is False
    account = "recorder-signing.chn_01ABC.ed25519-ff"
    assert store.get(account) is None
    store.put(account, b"seed")
    assert store.get(account) == b"seed"
    [name] = secrets.items
    assert name.startswith("abc123.recorder.")
    store.delete(account)
    assert store.get(account) is None
