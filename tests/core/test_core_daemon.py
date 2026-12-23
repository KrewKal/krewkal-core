"""The daemon over real Unix sockets: permissions, the split between decision and admin
sockets (threat model X5), framing limits, client-kind rules and run methods."""

from __future__ import annotations

import json
import os
import socket
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from krewkal.core.daemon import (
    ADMIN_KINDS,
    DECISION_KINDS,
    MAX_MESSAGE,
    METHODS,
    Daemon,
    main,
)
from krewkal.core.errors import KrewkalError, UnsafeHomeError
from krewkal.core.paths import KrewkalHome
from krewkal.core.peercred import PeerCred, peer_credentials
from krewkal.core.seams import MemoryRecordSink, PresenceResult
from tests.core.core_helpers import MemorySecrets, ScriptedPresence, approve_policy, write_task


class Client:
    """A minimal line-framed JSON-RPC client for tests."""

    def __init__(self, path: Path) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(str(path))
        self.file = self.sock.makefile("rb")
        self.next_id = 0

    def raw(self, data: bytes) -> dict[str, Any]:
        self.sock.sendall(data)
        line = self.file.readline()
        assert line, "connection closed"
        result: dict[str, Any] = json.loads(line)
        return result

    def call(self, method: str, kind: str, **params: Any) -> dict[str, Any]:
        self.next_id += 1
        body = {
            "jsonrpc": "2.0",
            "id": self.next_id,
            "method": method,
            "params": {"client": {"kind": kind, "version": "test"}, **params},
        }
        return self.raw(json.dumps(body).encode() + b"\n")

    def close(self) -> None:
        self.file.close()
        self.sock.close()


def err(reply: dict[str, Any]) -> str:
    assert "error" in reply, reply
    return str(reply["error"]["data"]["code"])


@pytest.fixture
def presence() -> ScriptedPresence:
    return ScriptedPresence()


@pytest.fixture
def daemon(presence: ScriptedPresence) -> Iterator[Daemon]:
    d = Daemon(
        KrewkalHome.resolve(),
        presence=presence,
        records=MemoryRecordSink(),
        secret_backend=MemorySecrets(),
    )
    d.start()
    yield d
    d.stop()


@pytest.fixture
def admin(daemon: Daemon) -> Iterator[Client]:
    c = Client(daemon.home.admin_socket)
    yield c
    c.close()


@pytest.fixture
def decision(daemon: Daemon) -> Iterator[Client]:
    c = Client(daemon.home.decision_socket)
    yield c
    c.close()


@pytest.fixture
def ws(tmp_path: Path, daemon: Daemon) -> Path:
    w = tmp_path / "ws"
    w.mkdir()
    write_task(w)
    approve_policy(daemon.store, w)
    return w


def test_socket_and_directory_modes(daemon: Daemon) -> None:
    for sock in (daemon.home.decision_socket, daemon.home.admin_socket):
        info = sock.stat()
        assert stat.S_ISSOCK(info.st_mode)
        assert stat.S_IMODE(info.st_mode) == 0o600
        assert info.st_uid == os.getuid()
    assert stat.S_IMODE(daemon.home.run_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(daemon.home.root.stat().st_mode) == 0o700
    records = daemon.records
    assert isinstance(records, MemoryRecordSink)
    assert records.records[0]["type"] == "daemon.started"


def test_refuses_to_start_with_loose_run_dir() -> None:
    home = KrewkalHome.resolve()
    home.ensure()
    os.chmod(home.run_dir, 0o755)  # noqa: S103 - the unsafe mode under test
    with pytest.raises(UnsafeHomeError):
        Daemon(home, secret_backend=MemorySecrets()).start()


def test_second_daemon_for_same_home_refused(daemon: Daemon) -> None:
    with pytest.raises(KrewkalError, match="already running"):
        Daemon(daemon.home, secret_backend=MemorySecrets()).start()


def test_peer_check(daemon: Daemon) -> None:
    a, b = socket.socketpair(socket.AF_UNIX)
    try:
        cred = peer_credentials(a)
        assert cred.uid == os.getuid()
        assert cred.pid == os.getpid()
    finally:
        a.close()
        b.close()
    assert daemon.peer_allowed(PeerCred(uid=os.getuid(), pid=1))
    assert not daemon.peer_allowed(PeerCred(uid=os.getuid() + 1, pid=1))


def test_connection_from_other_uid_closed_before_reading(daemon: Daemon) -> None:
    daemon.uid = os.getuid() + 1  # the daemon now treats this test process as another user
    c = Client(daemon.home.decision_socket)
    try:
        # The daemon closes without reading. If our bytes arrived first, Linux answers the
        # close with a reset instead of end-of-file; either way no reply may come back.
        try:
            c.sock.sendall(b'{"jsonrpc":"2.0","id":1,"method":"daemon.health"}\n')
            reply = c.file.readline()
        except (ConnectionResetError, BrokenPipeError):
            reply = b""
        assert reply == b""
    finally:
        c.close()
        daemon.uid = os.getuid()


def test_health_on_both_sockets(admin: Client, decision: Client) -> None:
    for client, kind in ((admin, "cli"), (decision, "shim")):
        result = client.call("daemon.health", kind)["result"]
        assert result["status"] == "ok"
        assert result["runs_active"] == 0


def test_client_kind_must_match_socket(admin: Client, decision: Client) -> None:
    assert err(decision.call("daemon.health", "cli")) == "not_permitted"
    assert err(admin.call("daemon.health", "shim")) == "not_permitted"


@pytest.mark.parametrize("method", sorted(METHODS))
def test_admin_only_methods_are_not_served_on_decision_socket(
    decision: Client, method: str
) -> None:
    spec = METHODS[method]
    if spec.who & DECISION_KINDS:
        return
    for kind in sorted(DECISION_KINDS):
        assert err(decision.call(method, kind)) == "not_permitted"


@pytest.mark.parametrize("method", sorted(METHODS))
def test_every_method_rejects_unlisted_kinds(admin: Client, decision: Client, method: str) -> None:
    spec = METHODS[method]
    for kind in sorted(ADMIN_KINDS - spec.who):
        assert err(admin.call(method, kind)) == "not_permitted"
    for kind in sorted(DECISION_KINDS - spec.who):
        assert err(decision.call(method, kind)) == "not_permitted"


def test_framing_errors(admin: Client) -> None:
    assert err(admin.raw(b"not json\n")) == "parse_error"
    assert err(admin.raw(b'{"id":1}\n')) == "invalid_request"
    assert err(admin.raw(b'{"jsonrpc":"2.0","id":2,"method":"x.y","params":{}}\n')) == (
        "method_not_found"
    )
    reply = admin.raw(b'{"jsonrpc":"2.0","id":3,"method":"daemon.health","params":{}}\n')
    assert err(reply) == "invalid_params"
    assert reply["id"] == 3
    planned = admin.call("alert.list", "cli")
    assert err(planned) == "method_not_found"
    assert planned["error"]["data"]["planned"] is True


def test_too_large_message_is_rejected(daemon: Daemon) -> None:
    c = Client(daemon.home.admin_socket)
    try:
        reply = c.raw(b"x" * (MAX_MESSAGE + 1) + b"\n")
        assert err(reply) == "too_large"
        assert c.file.readline() == b""
    finally:
        c.close()


def test_token_required(decision: Client) -> None:
    assert err(decision.call("post.create", "mcp", post={})) == "token_invalid"


def test_run_lifecycle_over_sockets(
    admin: Client, decision: Client, ws: Path, daemon: Daemon
) -> None:
    started = admin.call("run.start", "cli", workspace=str(ws), task_path="task.md")["result"]
    run_id = started["run_id"]
    assert started["state"] == "active"
    assert started["started_by"]["via"] == "cli"
    # An agent cannot start a run from the decision socket.
    assert err(decision.call("run.start", "mcp", workspace=str(ws), task_path="task.md")) == (
        "not_permitted"
    )
    reg = decision.call(
        "agent.register",
        "mcp",
        tool="claude_code",
        session_id="s1",
        reported_agent_id="main",
        cwd=str(ws),
    )["result"]
    token = reg["agent_token"]
    status = decision.call("run.status", "mcp", agent_token=token)["result"]
    assert status["run_id"] == run_id
    assert len(status["members"]) == 1
    assert (
        err(
            decision.call(
                "run.status", "mcp", agent_token=token, run_id="run_01JF0000000000000000000000"
            )
        )
        == "not_permitted"
    )
    # Agents may stop their own run; resuming needs the admin socket and presence.
    paused = decision.call("run.pause", "mcp", agent_token=token)["result"]
    assert paused["state"] == "paused"
    assert err(decision.call("run.resume", "mcp", run_id=run_id)) == "not_permitted"
    assert admin.call("run.resume", "cli", run_id=run_id)["result"]["state"] == "active"
    by_ws = admin.call("run.status", "cli", workspace=str(ws))["result"]
    assert by_ws["run_id"] == run_id
    killed = decision.call("run.kill", "sdk", agent_token=token)["result"]
    assert killed["state"] == "killed"
    assert killed["state_reason"] == "person_kill"
    assert daemon.home.run_kill_file(run_id).exists()
    assert err(decision.call("run.status", "mcp", agent_token=token)) == "token_revoked"


def test_resume_without_presence_mechanism(
    admin: Client, ws: Path, presence: ScriptedPresence
) -> None:
    run_id = admin.call("run.start", "cli", workspace=str(ws), task_path="task.md")["result"][
        "run_id"
    ]
    admin.call("run.pause", "cli", run_id=run_id)
    presence.result = PresenceResult.UNAVAILABLE
    assert err(admin.call("run.resume", "cli", run_id=run_id)) == "presence_required"
    # Review fix: ending a paused run lifts the pause (the workspace then has no run), so
    # it needs presence like resume. Before the fix this call ended the run unchecked, and
    # any same-user process could escape a pause through the admin socket.
    assert err(admin.call("run.end", "cli", run_id=run_id)) == "presence_required"
    assert admin.call("run.status", "cli", run_id=run_id)["result"]["state"] == "paused"
    presence.result = PresenceResult.OK
    assert admin.call("run.end", "cli", run_id=run_id)["result"]["state"] == "ended"
    assert presence.requests[-1].action == "run_end_paused"


def test_ending_an_active_run_needs_presence(
    admin: Client, ws: Path, presence: ScriptedPresence
) -> None:
    # ADR 0028: ending an active run lifts its caps, deadline and rules, so it needs a
    # person like resume. Before, any same-user process could end it over the admin socket.
    run_id = admin.call("run.start", "cli", workspace=str(ws), task_path="task.md")["result"][
        "run_id"
    ]
    for result in (PresenceResult.UNAVAILABLE, PresenceResult.CANCELLED):
        presence.result = result
        assert err(admin.call("run.end", "cli", run_id=run_id)) in (
            "presence_required",
            "presence_failed",
        )
        assert admin.call("run.status", "cli", run_id=run_id)["result"]["state"] == "active"
    presence.result = PresenceResult.OK
    assert admin.call("run.end", "cli", run_id=run_id)["result"]["state"] == "ended"
    assert presence.requests[-1].action == "run_end"
    assert "active" in presence.requests[-1].summary


def test_default_daemon_has_no_presence(tmp_path: Path) -> None:
    d = Daemon(KrewkalHome.resolve(), secret_backend=MemorySecrets())
    d.start()
    try:
        w = tmp_path / "w"
        w.mkdir()
        write_task(w)
        approve_policy(d.store, w)
        c = Client(d.home.admin_socket)
        reply = c.call("run.start", "cli", workspace=str(w), task_path="task.md")
        c.close()
        assert err(reply) == "presence_required"
    finally:
        d.stop()


def test_stop_removes_sockets(presence: ScriptedPresence) -> None:
    d = Daemon(KrewkalHome.resolve(), presence=presence, secret_backend=MemorySecrets())
    d.start()
    d.stop()
    d.stop()
    assert not d.home.decision_socket.exists()
    assert not d.home.admin_socket.exists()


def test_register_rejects_unknown_method_name() -> None:
    d = Daemon(KrewkalHome.resolve(), secret_backend=MemorySecrets())
    with pytest.raises(ValueError, match="not a local API method"):
        d.register("bogus.method", lambda _d, _p, _c: None)


def test_main_refuses_without_keychain(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 1
    assert "insecure-file-keys" in capsys.readouterr().err


def test_hand_edited_config_raises_alert(presence: ScriptedPresence) -> None:
    home = KrewkalHome.resolve()
    home.ensure()
    home.config.write_text('schema = "krewkal.config/1"\n')
    os.chmod(home.config, 0o600)
    sink = MemoryRecordSink()
    d = Daemon(home, presence=presence, records=sink, secret_backend=MemorySecrets())
    d.start()
    try:
        assert d.config is not None
        assert not d.config.judges_enabled
        assert sink.of_type("alert")[0]["attrs"]["error.type"] == "config_hand_edited"
    finally:
        d.stop()
