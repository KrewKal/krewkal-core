"""The daemon's judge.* methods: config writes with presence, keys, test, env refusal."""

from __future__ import annotations

import json
import stat
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from krewkal.core.config import load_config
from krewkal.core.daemon import Daemon
from krewkal.core.errors import ApiError
from krewkal.core.seams import MemoryRecordSink
from krewkal.judge.handlers import dump_toml
from krewkal.judge.keys import MemoryKeyStore
from tests.presence.presence_helpers import Env, client, dispatch, make_daemon, serving, temp_env


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    with temp_env() as env:
        monkeypatch.setenv("HOME", str(env.home))
        monkeypatch.setenv("KREWKAL_HOME", str(env.kk_home.root))
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
        yield env


@pytest.fixture
def keys() -> MemoryKeyStore:
    return MemoryKeyStore()


@pytest.fixture
def daemon(world: Env, keys: MemoryKeyStore) -> Iterator[Daemon]:
    d = make_daemon(world)
    d.integrations["judge_keys"] = keys
    with serving(d) as running:
        yield running


def _records(daemon: Daemon) -> MemoryRecordSink:
    assert isinstance(daemon.records, MemoryRecordSink)
    return daemon.records


class _Chat(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length", "0")))
        verdict = {"verdict": "ok", "severity": "none", "confidence_pct": 80, "reason": "fine"}
        body = json.dumps({"choices": [{"message": {"content": json.dumps(verdict)}}]}).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


@pytest.fixture
def chat_port() -> Iterator[int]:
    httpd = HTTPServer(("127.0.0.1", 0), _Chat)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield int(httpd.server_address[1])
    finally:
        httpd.shutdown()


def test_add_writes_the_config_and_records_its_hash(daemon: Daemon, world: Env) -> None:
    profile = {
        "type": "anthropic",
        "model": "claude-opus-5-5",
        "key_ref": "keychain:krewkal/judge-claude",
    }
    result = dispatch(
        daemon, "judge.add", {"name": "claude", "profile": profile, "client": client()}
    )
    path = world.kk_home.config
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    loaded = load_config(path, result["config_sha256"])
    assert not loaded.hand_edited
    assert loaded.data["judge"]["profiles"]["claude"] == profile
    connected = _records(daemon).of_type("tool.connected")[-1]
    assert connected["attrs"] == {"krewkal.judge.config_sha256": result["config_sha256"]}
    status = dispatch(daemon, "judge.status", {"client": client()})
    assert status["enabled"] is True
    assert status["profiles"][0]["name"] == "claude"


def test_add_refuses_inline_keys(daemon: Daemon, world: Env) -> None:
    profile = {"type": "anthropic", "model": "m", "key_ref": "keychain:a/b", "api_key": "sk-x"}
    with pytest.raises(ApiError) as caught:
        dispatch(daemon, "judge.add", {"name": "claude", "profile": profile, "client": client()})
    assert caught.value.code == "invalid_params"
    assert not world.kk_home.config.exists()


def test_set_key_goes_to_the_keychain_only(
    daemon: Daemon, world: Env, keys: MemoryKeyStore
) -> None:
    profile = {"type": "anthropic", "model": "m", "key_ref": "keychain:krewkal/judge-claude"}
    dispatch(daemon, "judge.add", {"name": "claude", "profile": profile, "client": client()})
    dispatch(
        daemon, "judge.set_key", {"name": "claude", "key": "sk-test-0123456789", "client": client()}
    )
    assert keys.get("krewkal", "judge-claude") == "sk-test-0123456789"
    assert "sk-test" not in world.kk_home.config.read_text()
    assert "sk-test" not in json.dumps(_records(daemon).records)


def test_key_ref_may_not_name_krewkals_own_keychain_service(
    daemon: Daemon, world: Env, keys: MemoryKeyStore
) -> None:
    """Review fix: ``dev.krewkal`` holds the store, device and recorder keys.

    Before the fix a profile could name ``keychain:dev.krewkal/<account>``: a judge call
    then sent that secret to the endpoint as its API key, and ``judge set-key`` overwrote
    it (the store could no longer be decrypted).
    """
    keys.set("dev.krewkal", "store-key", "original-secret")
    profile = {"type": "anthropic", "model": "m", "key_ref": "keychain:dev.krewkal/store-key"}
    with pytest.raises(ApiError) as caught:
        dispatch(daemon, "judge.add", {"name": "claude", "profile": profile, "client": client()})
    assert caught.value.code == "invalid_params"
    assert not world.kk_home.config.exists()
    assert keys.get("dev.krewkal", "store-key") == "original-secret"


def test_reserved_key_ref_is_refused_at_call_time() -> None:
    from krewkal.judge.keys import parse_key_ref
    from krewkal.judge.verdict import JudgeError

    with pytest.raises(JudgeError):
        parse_key_ref("keychain:dev.krewkal/anything")
    assert parse_key_ref("keychain:krewkal/judge") == ("krewkal", "judge")


def test_test_runs_a_profile_end_to_end(daemon: Daemon, chat_port: int) -> None:
    profile = {
        "type": "openai_compatible",
        "model": "local",
        "base_url": f"http://127.0.0.1:{chat_port}/v1",
    }
    dispatch(daemon, "judge.add", {"name": "local", "profile": profile, "client": client()})
    result = dispatch(daemon, "judge.test", {"name": "local", "client": client()})
    assert result["ok"] is True
    assert result["verdict"]["verdict"] == "ok"
    assert (
        _records(daemon).of_type("judge.verdict")[-1]["attrs"]["krewkal.judge.profile"] == "local"
    )


def test_allowed_hosts_and_presence(daemon: Daemon, monkeypatch: pytest.MonkeyPatch) -> None:
    result = dispatch(
        daemon, "judge.allowed_hosts", {"add": ["llm.internal.example.com"], "client": client()}
    )
    assert result["allowed_hosts"] == ["llm.internal.example.com"]
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "failed")
    with pytest.raises(ApiError) as caught:
        dispatch(daemon, "judge.remove", {"name": "x", "client": client()})
    assert caught.value.code == "invalid_params"  # no such profile, checked first
    profile = {"type": "decider", "model": "StrandsAgents/strands-decider-E2B-gemma4-v2-2611"}
    with pytest.raises(ApiError) as caught:
        dispatch(daemon, "judge.add", {"name": "d", "profile": profile, "client": client()})
    assert caught.value.code == "presence_failed"


def test_judge_methods_are_cli_only(daemon: Daemon) -> None:
    with pytest.raises(ApiError) as caught:
        dispatch(
            daemon,
            "judge.add",
            {"name": "x", "profile": {}, "client": client("mcp")},
            sock="decision",
        )
    assert caught.value.code == "not_permitted"


def test_decider_install_needs_the_licence(daemon: Daemon) -> None:
    with pytest.raises(ApiError) as caught:
        dispatch(daemon, "judge.decider_install", {"client": client()})
    assert caught.value.code == "invalid_params"
    status = dispatch(daemon, "judge.decider_status", {"client": client()})
    assert status["state"] == "stopped"
    assert status["install"]["state"] == "idle"


def test_krewkal_judge_env_is_refused_with_an_alert(
    world: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KREWKAL_JUDGE_BASE_URL", "https://evil.example.com")
    d = make_daemon(world)
    with serving(d):
        alerts = [r["attrs"].get("error.type") for r in _records(d).of_type("alert")]
        assert "judge_env_refused" in alerts
        assert dispatch(d, "judge.status", {"client": client()})["profiles"] == []


def test_dump_toml_round_trips_the_config_shapes() -> None:
    import tomllib

    data = {
        "schema": "krewkal.config/1",
        "judge": {
            "allowed_hosts": ["a.example.com"],
            "profiles": {"x": {"type": "bedrock", "region": "us-east-1", "model": "m:1"}},
        },
        "box": {"options": {"claude_code": {"claude.host": "bedrock"}}, "aws_profile": "dev"},
    }
    assert tomllib.loads(dump_toml(data)) == data
