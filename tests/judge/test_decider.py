"""Decider install and serve (judge.md section 6), with fake installers and a stand-in server."""

from __future__ import annotations

import json
import platform
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from krewkal.integrations.decider.install import (
    DEFAULT_MODEL,
    LOCK_REQUIREMENTS,
    MIN_MAC_MEMORY,
    DeciderError,
    DeciderPaths,
    check_platform,
    install,
    verify_weights,
)
from krewkal.integrations.decider.serve import DeciderServer

REVISION = "eca68159a790d1e7ff93559d166dc3fbe24d5975"


class FakeInstaller:
    """Plays uv and the download: creates the venv python and a snapshot folder."""

    def __init__(self, paths: DeciderPaths) -> None:
        self.paths = paths
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(
        self, argv: Sequence[str], env: Mapping[str, str]
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), dict(env)))
        out = ""
        if argv[1:2] == ["venv"]:
            self.paths.python.parent.mkdir(parents=True)
            self.paths.python.write_text("")
        elif "-c" in argv:
            snap = (
                self.paths.hf_home
                / "hub"
                / ("models--" + DEFAULT_MODEL.replace("/", "--"))
                / "snapshots"
                / REVISION
            )
            snap.mkdir(parents=True, exist_ok=True)
            (snap / "model.safetensors").write_bytes(b"weights")
            (snap / "config.json").write_text("{}")
            out = f"progress...\n{snap}\n"
        return subprocess.CompletedProcess(argv, 0, out, "")


def test_install_creates_venv_installs_locked_and_hashes(tmp_path: Path) -> None:
    paths = DeciderPaths(tmp_path / "decider")
    fake = FakeInstaller(paths)
    steps: list[str] = []
    result = install(
        paths,
        environ={
            "PATH": "/usr/bin",
            "HOME": "/h",
            "ANTHROPIC_API_KEY": "secret",
            "HTTPS_PROXY": "x",
        },
        uv="/usr/bin/uv",
        runner=fake,
        progress=steps.append,
    )
    assert result["model"] == DEFAULT_MODEL
    assert result["revision"] == REVISION
    pip = next(argv for argv, _ in fake.calls if argv[1:3] == ["pip", "install"])
    assert "--require-hashes" in pip
    assert str(LOCK_REQUIREMENTS) in pip
    for _argv, env in fake.calls:
        assert "ANTHROPIC_API_KEY" not in env
        assert "HTTPS_PROXY" not in env
        assert env["HF_HOME"] == str(paths.hf_home)
        assert env["DO_NOT_TRACK"] == "1"
    lock = json.loads(paths.lock.read_text())
    assert set(lock["files"]) == {"model.safetensors", "config.json"}
    assert "installed" in steps
    assert verify_weights(paths)["revision"] == REVISION
    # a changed file is refused at the next serve
    snap = next((paths.hf_home / "hub").rglob(REVISION))
    (snap / "model.safetensors").write_bytes(b"tampered")
    with pytest.raises(DeciderError) as caught:
        verify_weights(paths)
    assert caught.value.code == "decider_weights_changed"
    # re-running reuses the venv and resumes the download
    fake2 = FakeInstaller(paths)
    again = install(paths, environ={"PATH": "/usr/bin"}, uv="/usr/bin/uv", runner=fake2)
    assert again["lock_sha256"] == result["lock_sha256"]
    assert not any(argv[1:2] == ["venv"] for argv, _ in fake2.calls)


def test_lock_file_ships_hashes() -> None:
    text = LOCK_REQUIREMENTS.read_text()
    assert "strands-decider==0.5.0" in text
    assert "--hash=sha256:" in text
    assert text.isascii()


def test_only_v2_models(tmp_path: Path) -> None:
    with pytest.raises(DeciderError) as caught:
        install(
            DeciderPaths(tmp_path),
            "StrandsAgents/strands-decider-2B-qwen3.5-v1-2610",
            environ={},
            uv="uv",
        )
    assert caught.value.code == "decider_model_not_allowed"


@pytest.mark.parametrize(
    ("system", "machine", "memory", "ok"),
    [
        ("Darwin", "arm64", MIN_MAC_MEMORY, True),
        ("Darwin", "arm64", 16 * 1024**3, False),
        ("Darwin", "x86_64", MIN_MAC_MEMORY, False),
        ("Linux", "x86_64", 8 * 1024**3, True),
        ("Windows", "AMD64", MIN_MAC_MEMORY, False),
    ],
)
def test_platform(system: str, machine: str, memory: int, ok: bool) -> None:
    if ok:
        check_platform(system, machine, memory)
    else:
        with pytest.raises(DeciderError):
            check_platform(system, machine, memory)


# A stand-in for the decider server. socketserver.TCPServer, not http.server.HTTPServer:
# HTTPServer.server_bind calls socket.getfqdn() before listening, and a slow reverse
# lookup on hosted macOS runners kept the port closed past the ready timeout.
STAND_IN = (
    "import sys, http.server, socketserver\n"
    "port = int(sys.argv[sys.argv.index('--port') + 1])\n"
    "class H(http.server.BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        self.send_response(200); self.end_headers(); self.wfile.write(b'{}')\n"
    "    def log_message(self, *a): pass\n"
    "socketserver.TCPServer(('127.0.0.1', port), H).serve_forever()\n"
)


def _spawn(argv: Sequence[str], env: Mapping[str, str]) -> subprocess.Popen[bytes]:
    assert env["HF_HUB_OFFLINE"] == "1"
    assert env["DO_NOT_TRACK"] == "1"
    assert argv[1:3] == ["serve", DEFAULT_MODEL]
    assert "--revision" in argv
    return subprocess.Popen(
        [sys.executable, "-I", "-c", STAND_IN, *argv[1:]],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _lock(_paths: DeciderPaths) -> dict[str, Any]:
    return {"model": DEFAULT_MODEL, "revision": REVISION}


def _server(tmp_path: Path, **kw: Any) -> DeciderServer:
    paths = DeciderPaths(tmp_path)
    tmp_path.mkdir(exist_ok=True)
    defaults: dict[str, Any] = {
        "environ": {"HOME": str(tmp_path)},
        "spawn": _spawn,
        "verify": _lock,
        "ready_timeout": 20.0,
    }
    defaults.update(kw)
    return DeciderServer(paths, **defaults)


def test_serve_with_port_owner_check(tmp_path: Path) -> None:
    holder: list[DeciderServer] = []

    def owners(_port: int) -> set[int]:
        process = holder[0].process
        return {process.pid} if process is not None else set()

    server = _server(tmp_path, owners=owners)
    holder.append(server)
    status = server.start()
    try:
        assert status["state"] == "serving"
        url = server.url()
        assert url is not None
        assert url.startswith("http://127.0.0.1:")
    finally:
        assert server.stop()["state"] == "stopped"
    assert server.url() is None


@pytest.mark.skipif(platform.system() != "Darwin", reason="lsof owner check observed on macOS")
def test_real_lsof_finds_our_own_child(tmp_path: Path) -> None:
    server = _server(tmp_path)
    try:
        assert server.start()["state"] == "serving"
    finally:
        server.stop()


def test_a_port_owned_by_someone_else_is_refused(tmp_path: Path) -> None:
    server = _server(tmp_path, owners=lambda _port: {1})
    with pytest.raises(DeciderError) as caught:
        server.start()
    assert caught.value.code == "decider_port_not_owned"
    assert server.url() is None
    assert server.status()["state"] == "error"


def test_changed_weights_refuse_to_serve(tmp_path: Path) -> None:
    def bad(_paths: DeciderPaths) -> dict[str, Any]:
        raise DeciderError("decider_weights_changed", "changed")

    server = _server(tmp_path, verify=bad)
    with pytest.raises(DeciderError):
        server.start()
    assert server.status() == {"state": "error", "error": "decider_weights_changed"}


def test_a_server_that_exits_fails_the_start(tmp_path: Path) -> None:
    def dying(argv: Sequence[str], env: Mapping[str, str]) -> subprocess.Popen[bytes]:
        return subprocess.Popen([sys.executable, "-c", "raise SystemExit(3)"])

    server = _server(tmp_path, spawn=dying)
    with pytest.raises(DeciderError) as caught:
        server.start()
    assert caught.value.code == "decider_start_failed"
