"""Connector file edits for each tool, against a temporary home (no daemon, no tools).

Claude Code's own CLI is replaced by a scripted runner that writes the files Claude Code
2.1.353 was seen to write (``known_marketplaces.json``, ``installed_plugins.json`` and
``enabledPlugins``); git is real, so the plugin commit and its SHA pin are real.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from krewkal.connectors import claude_code, codex, cursor, kiro_cli, kiro_crew, registry, state
from krewkal.connectors.common import (
    ConnectorError,
    Env,
    Result,
    count_ours,
    default_runner,
    is_ours,
    shim_command,
)
from krewkal.core import governed
from krewkal.core.runs import root_sha256

GIT = "/usr/bin/git"


class FakeClaude:
    """Writes what ``claude plugin ...`` writes, from the marketplace files on disk."""

    def __init__(self, user_home: Path) -> None:
        self.cfg = user_home / ".claude"
        self.calls: list[list[str]] = []

    def _json(self, name: str) -> dict[str, Any]:
        path = self.cfg / name
        return json.loads(path.read_text()) if path.exists() else {}

    def _put(self, name: str, value: dict[str, Any]) -> None:
        path = self.cfg / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def __call__(self, argv: Sequence[str], env: Mapping[str, str], cwd: Path | None) -> Result:
        if Path(argv[0]).name != "claude":
            return default_runner(argv, env, cwd)
        args = list(argv[1:])
        self.calls.append(args)
        known = self._json("plugins/known_marketplaces.json")
        settings = self._json("settings.json")
        installed = self._json("plugins/installed_plugins.json") or {"version": 2, "plugins": {}}
        if args[:3] == ["plugin", "marketplace", "add"]:
            known["krewkal-local"] = {"source": {"source": "directory", "path": args[3]}}
        elif args[:3] == ["plugin", "marketplace", "update"]:
            pass
        elif args[:3] == ["plugin", "marketplace", "remove"]:
            known.pop("krewkal-local", None)
        elif args[:2] == ["plugin", "install"]:
            mkt = Path(known["krewkal-local"]["source"]["path"])
            doc = json.loads((mkt / ".claude-plugin" / "marketplace.json").read_text())
            source = doc["plugins"][0]["source"]
            cache = (
                self.cfg / "plugins" / "cache" / "krewkal-local" / "krewkal" / source["sha"][:12]
            )
            subprocess.run([GIT, "clone", "-q", source["url"], str(cache)], check=True)
            subprocess.run([GIT, "-C", str(cache), "checkout", "-q", source["sha"]], check=True)
            installed["plugins"]["krewkal@krewkal-local"] = [
                {"scope": "user", "installPath": str(cache), "gitCommitSha": source["sha"]}
            ]
            settings.setdefault("enabledPlugins", {})["krewkal@krewkal-local"] = True
        elif args[:2] == ["plugin", "uninstall"]:
            for item in installed["plugins"].pop("krewkal@krewkal-local", []):
                shutil.rmtree(item["installPath"], ignore_errors=True)
            settings.get("enabledPlugins", {}).pop("krewkal@krewkal-local", None)
        elif args == ["--version"]:
            return Result(0, "2.1.353 (Claude Code)\n", "")
        self._put("plugins/known_marketplaces.json", known)
        self._put("settings.json", settings)
        self._put("plugins/installed_plugins.json", installed)
        return Result(0, "", "")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    user_home = tmp_path / "home"
    (user_home / ".kiro" / "crew").mkdir(parents=True)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir()
    claude.write_text("#!/bin/sh\nexit 0\n")
    claude.chmod(0o755)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    return Env(
        user_home=user_home,
        kk_home=user_home / ".krewkal",
        python=sys.executable,
        bins={"claude": str(claude), "git": GIT},
        workspace=workspace,
        runner=FakeClaude(user_home),
    )


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# -- shared ----------------------------------------------------------------------------


def test_shim_command_runs_the_shim_and_fails_closed_without_a_daemon(env: Env) -> None:
    # A governed workspace (ADR 0031a): outside one, a missing daemon does not block.
    assert env.workspace is not None
    governed.write_marker(str(env.kk_home), root_sha256(os.path.realpath(env.workspace)))
    command = shim_command(env, "kiro_crew", "PreToolUse", "policy")
    assert is_ours(command)
    assert " -I -m krewkal hook kiro_crew PreToolUse " in command
    payload = {
        "hook_event_name": "PreToolUse",
        "cwd": str(env.workspace),
        "tool_name": "ls",
        "tool_input": {"command": "ls"},
        "subagent_id": "a1",
    }
    proc = subprocess.run(  # noqa: S602 - the tools run hook commands through a shell
        command,
        shell=True,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "could not check this call" in proc.stderr


def test_aliases_and_unknown_tool() -> None:
    assert registry.resolve("claude") == "claude_code"
    assert registry.resolve("Kiro") == "kiro_cli"
    assert registry.resolve("kirocrew") == "kiro_crew"
    with pytest.raises(ConnectorError, match="unknown tool"):
        registry.resolve("vim")


def test_state_round_trip(env: Env) -> None:
    state.put(env.kk_home, "cursor", {"scope": "user"})
    assert state.load(env.kk_home) == {"cursor": {"scope": "user"}}
    assert (state.state_path(env.kk_home).stat().st_mode & 0o777) == 0o600
    assert state.drop(env.kk_home, "cursor") == {"scope": "user"}
    assert state.load(env.kk_home) == {}


# -- Claude Code -----------------------------------------------------------------------


def test_claude_plugin_is_pinned_by_sha_and_has_blocking_policy_hook(env: Env) -> None:
    changes, extra = claude_code.connect(env, scope="user", dry_run=False)
    sha = extra["plugin_sha"]
    assert len(sha) == 40
    mkt = read(claude_code.marketplace_dir(env) / ".claude-plugin" / "marketplace.json")
    source = mkt["plugins"][0]["source"]
    assert source == {"source": "url", "url": claude_code.plugin_dir(env).as_uri(), "sha": sha}
    hooks = read(Path(extra["install_path"]) / "hooks" / "hooks.json")["hooks"]
    pre = hooks["PreToolUse"][0]["hooks"][0]
    assert pre["onFailure"] == "block"
    assert pre["timeout"] == 10
    assert "--path policy" in pre["command"]
    assert set(hooks) == {
        "PreToolUse",
        "PostToolUse",
        "SessionStart",
        "UserPromptSubmit",
        "SubagentStart",
        "SubagentStop",
        "Stop",
    }
    assert all("onFailure" not in h for g in hooks["PostToolUse"] for h in g["hooks"])
    # The prompt hook only observes (ADR 0030): it never blocks a prompt.
    prompt = hooks["UserPromptSubmit"][0]["hooks"][0]
    assert "--path observe" in prompt["command"]
    assert "onFailure" not in prompt
    skill = Path(extra["install_path"]) / "skills" / "krewkal" / "SKILL.md"
    assert skill.read_text().startswith("---\nname: krewkal\n")
    assert not (Path(extra["install_path"]) / ".mcp.json").exists()  # no MCP server yet
    level, checks = claude_code.doctor(env, extra)
    assert level == "guarded", checks
    assert [c.action for c in changes].count("run") == 2


def test_claude_reconnect_keeps_one_plugin_and_the_same_pin(env: Env) -> None:
    _, first = claude_code.connect(env, scope="user", dry_run=False)
    _, second = claude_code.connect(env, scope="user", dry_run=False)
    assert first["plugin_sha"] == second["plugin_sha"]  # same content, same commit
    installed = read(env.user_home / ".claude" / "plugins" / "installed_plugins.json")
    assert list(installed["plugins"]) == ["krewkal@krewkal-local"]


def test_claude_doctor_reports_disable_all_hooks_and_double_registration(env: Env) -> None:
    _, extra = claude_code.connect(env, scope="user", dry_run=False)
    assert env.workspace is not None
    project = env.workspace / ".claude" / "settings.json"
    project.parent.mkdir()
    project.write_text(json.dumps({"disableAllHooks": True}))
    user = env.user_home / ".claude" / "settings.json"
    doc = read(user)
    doc["hooks"] = {
        "PreToolUse": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "command",
                        "command": shim_command(env, "claude_code", "PreToolUse", "policy"),
                    }
                ],
            }
        ]
    }
    user.write_text(json.dumps(doc))
    level, checks = claude_code.doctor(env, extra)
    assert level == "advisory"
    names = {c.name: c.status for c in checks}
    assert names["disableAllHooks"] == "fail"
    assert names["double registration"] == "warn"


def test_claude_doctor_catches_a_changed_pin(env: Env) -> None:
    _, extra = claude_code.connect(env, scope="user", dry_run=False)
    level, checks = claude_code.doctor(env, {**extra, "plugin_sha": "0" * 40})
    assert level == "advisory"
    assert any(c.name == "plugin pin" and c.status == "fail" for c in checks)


def test_claude_disconnect_removes_plugin_and_files(env: Env) -> None:
    _, extra = claude_code.connect(env, scope="user", dry_run=False)
    claude_code.disconnect(env, extra, dry_run=False)
    assert not (env.kk_home / "connectors" / "claude_code").exists()
    settings = read(env.user_home / ".claude" / "settings.json")
    assert "krewkal@krewkal-local" not in settings.get("enabledPlugins", {})
    level, _ = claude_code.doctor(env, extra)
    assert level == "not connected"


def test_claude_dry_run_changes_nothing(env: Env) -> None:
    changes, extra = claude_code.connect(env, scope="user", dry_run=True)
    assert extra == {}
    assert changes
    assert not env.kk_home.exists()
    assert not (env.user_home / ".claude").exists()


def test_claude_project_scope_is_refused(env: Env) -> None:
    with pytest.raises(ConnectorError, match="user scope"):
        claude_code.connect(env, scope="project", dry_run=False)


# -- Kiro CLI --------------------------------------------------------------------------


def test_kiro_writes_v3_hooks_v2_agent_and_default(env: Env) -> None:
    settings = env.user_home / ".kiro" / "settings" / "cli.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"chat.defaultAgent": "mine", "other": 1}))
    _, extra = kiro_cli.connect(env, scope="user", dry_run=False)
    assert extra == {"previous_default_agent": "mine"}
    v3 = read(kiro_cli.global_hooks_path(env))
    assert v3["version"] == "v1"
    pre = next(h for h in v3["hooks"] if h["trigger"] == "PreToolUse")
    assert pre["matcher"] == ".*"
    assert "kiro_cli PreToolUse" in pre["action"]["command"]
    agent = read(kiro_cli.agent_path(env))
    v2 = next(h for h in agent["hooks"] if h["trigger"] == "preToolUse")
    assert "kiro_cli PreToolUse" in v2["action"]["command"]  # v3 name for both engines
    assert read(settings) == {"chat.defaultAgent": "krewkal", "other": 1}
    entry = {"scope": "user", **extra}
    assert kiro_cli.doctor(env, entry)[0] == "guarded"
    # Kiro upgrades the agent file in place and keeps a .bak copy (observed).
    bak = kiro_cli.agent_path(env).with_name("krewkal.json.bak")
    bak.write_text(kiro_cli.agent_path(env).read_text())
    kiro_cli.disconnect(env, entry, dry_run=False)
    assert read(settings) == {"chat.defaultAgent": "mine", "other": 1}
    assert not kiro_cli.global_hooks_path(env).exists()
    assert not kiro_cli.agent_path(env).exists()
    assert not bak.exists()


def test_kiro_disconnect_without_previous_default_drops_the_key(env: Env) -> None:
    _, extra = kiro_cli.connect(env, scope="user", dry_run=False)
    assert extra == {"previous_default_agent": None}
    kiro_cli.disconnect(env, {"scope": "user", **extra}, dry_run=False)
    assert read(kiro_cli.settings_path(env)) == {}


def test_kiro_doctor_warns_when_default_agent_changed(env: Env) -> None:
    _, extra = kiro_cli.connect(env, scope="user", dry_run=False)
    kiro_cli.settings_path(env).write_text(json.dumps({"chat.defaultAgent": "other"}))
    level, checks = kiro_cli.doctor(env, {"scope": "user", **extra})
    assert level == "guarded"
    assert any(c.name == "default agent" and c.status == "warn" for c in checks)
    kiro_cli.global_hooks_path(env).unlink()
    assert kiro_cli.doctor(env, {"scope": "user", **extra})[0] == "advisory"


@pytest.mark.parametrize("scope", ["user", "project"])
def test_kiro_doctor_states_that_kiro_cli_fails_open(env: Env, scope: str) -> None:
    _, extra = kiro_cli.connect(env, scope=scope, dry_run=False)
    entry: dict[str, Any] = {"scope": scope, **extra}
    if scope == "project":
        entry["workspace"] = str(env.workspace)
    _, checks = kiro_cli.doctor(env, entry)
    fail_open = [c for c in checks if c.name == "fail-open"]
    assert len(fail_open) == 1
    assert fail_open[0].status == "warn"
    assert fail_open[0].detail.startswith("Kiro CLI fails open:")
    assert "times out" in fail_open[0].detail
    assert "crashes" in fail_open[0].detail


def test_kiro_project_scope_writes_workspace_hooks_only(env: Env) -> None:
    changes, _ = kiro_cli.connect(env, scope="project", dry_run=False)
    assert env.workspace is not None
    assert [c.path for c in changes] == [str(env.workspace / ".kiro" / "hooks" / "krewkal.json")]
    assert not kiro_cli.agent_path(env).exists()


# -- Kiro Crew -------------------------------------------------------------------------


def test_crew_entry_is_merged_and_removed_without_touching_others(env: Env) -> None:
    path = kiro_crew.hooks_path(env)
    other = {"id": "audit", "event": "PostToolUse", "command": "audit.sh", "run_count": 7}
    path.write_text(json.dumps({"hooks": [other], "extra": True}))
    kiro_crew.connect(env, scope="user", dry_run=False)
    kiro_crew.connect(env, scope="user", dry_run=False)  # idempotent
    doc = read(path)
    assert doc["extra"] is True
    ours = [h for h in doc["hooks"] if h.get("id") == "krewkal-pretool"]
    assert len(ours) == 1
    assert ours[0]["event"] == "PreToolUse"
    assert ours[0]["matcher"] == "*"
    assert ours[0]["enabled"] is True
    assert ours[0]["timeout"] == 10
    assert kiro_crew.doctor(env, {"kirocrew_home": str(path.parent)})[0] == "guarded"
    kiro_crew.disconnect(env, {"kirocrew_home": str(path.parent)}, dry_run=False)
    assert read(path) == {"hooks": [other], "extra": True}


def test_crew_disabled_entry_is_advisory(env: Env) -> None:
    kiro_crew.connect(env, scope="user", dry_run=False)
    path = kiro_crew.hooks_path(env)
    doc = read(path)
    doc["hooks"][0]["enabled"] = False
    path.write_text(json.dumps(doc))
    assert kiro_crew.doctor(env, {})[0] == "advisory"


def test_crew_needs_its_home(env: Env, tmp_path: Path) -> None:
    missing = Env(**{**env.__dict__, "kirocrew_home": tmp_path / "nope"})
    with pytest.raises(ConnectorError, match="does not exist"):
        kiro_crew.connect(missing, scope="user", dry_run=False)


# -- Cursor ----------------------------------------------------------------------------


def test_cursor_policy_hooks_fail_closed_and_user_hooks_survive(env: Env) -> None:
    path = cursor.hooks_path(env)
    path.parent.mkdir(parents=True)
    mine = {"command": "./audit.sh"}
    path.write_text(json.dumps({"version": 1, "hooks": {"preToolUse": [mine]}}))
    cursor.connect(env, scope="user", dry_run=False)
    cursor.connect(env, scope="user", dry_run=False)
    doc = read(path)
    assert doc["hooks"]["preToolUse"][0] == mine
    for event in ("preToolUse", "beforeReadFile"):
        ours = [h for h in doc["hooks"][event] if is_ours(h["command"])]
        assert len(ours) == 1
        assert ours[0]["failClosed"] is True
    assert all("failClosed" not in h for h in doc["hooks"]["postToolUse"])
    assert cursor.doctor(env, {"scope": "user"})[0] == "guarded"
    cursor.disconnect(env, {"scope": "user"}, dry_run=False)
    assert read(path) == {"version": 1, "hooks": {"preToolUse": [mine]}}


def test_cursor_doctor_flags_missing_fail_closed_and_claude_format_double(env: Env) -> None:
    cursor.connect(env, scope="user", dry_run=False)
    path = cursor.hooks_path(env)
    doc = read(path)
    for hook in doc["hooks"]["preToolUse"]:
        hook.pop("failClosed")
    path.write_text(json.dumps(doc))
    claude_settings = env.user_home / ".claude" / "settings.json"
    claude_settings.parent.mkdir(parents=True)
    claude_settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": shim_command(
                                        env, "claude_code", "PreToolUse", "policy"
                                    ),
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )
    level, checks = cursor.doctor(env, {"scope": "user"})
    assert level == "advisory"
    statuses = {c.name: c.status for c in checks}
    assert statuses["preToolUse"] == "fail"
    assert statuses["double registration"] == "warn"


def test_cursor_disconnect_deletes_a_file_it_created(env: Env) -> None:
    cursor.connect(env, scope="project", dry_run=False)
    assert env.workspace is not None
    path = env.workspace / ".cursor" / "hooks.json"
    assert path.exists()
    cursor.disconnect(env, {"scope": "project", "workspace": str(env.workspace)}, dry_run=False)
    assert not path.exists()


def test_invalid_json_is_never_overwritten(env: Env) -> None:
    path = cursor.hooks_path(env)
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    with pytest.raises(ConnectorError, match="not valid JSON"):
        cursor.connect(env, scope="user", dry_run=False)
    assert path.read_text() == "{not json"


def test_changed_files_are_backed_up_once(env: Env) -> None:
    path = cursor.hooks_path(env)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 1, "hooks": {}}))
    cursor.connect(env, scope="user", dry_run=False)
    backups = list((env.kk_home / "connectors" / "backups" / "cursor").iterdir())
    assert len(backups) == 1
    assert read(backups[0]) == {"version": 1, "hooks": {}}
    assert (backups[0].stat().st_mode & 0o777) == 0o600


# -- Codex -----------------------------------------------------------------------------


def test_codex_hooks_and_mcp_block(env: Env) -> None:
    with_mcp = Env(**{**env.__dict__, "mcp": True})
    config = codex.codex_home(env) / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('model = "x"\n')
    changes, _ = codex.connect(with_mcp, scope="user", dry_run=False)
    assert any("not live-tested" in c.detail for c in changes)
    doc = read(codex.hooks_path(env))
    pre = doc["hooks"]["PreToolUse"][0]
    assert pre["matcher"] == ".*"
    assert "codex PreToolUse" in pre["hooks"][0]["command"]
    text = config.read_text()
    assert text.startswith('model = "x"\n')
    assert "[mcp_servers.krewkal]" in text
    codex.connect(with_mcp, scope="user", dry_run=False)
    assert config.read_text().count("[mcp_servers.krewkal]") == 1
    assert count_ours(read(codex.hooks_path(env))) == 6
    level, checks = codex.doctor(env, {"scope": "user"})
    assert level == "guarded"
    assert any(c.name == "live test" for c in checks)
    codex.disconnect(env, {"scope": "user"}, dry_run=False)
    assert not codex.hooks_path(env).exists()
    assert config.read_text() == 'model = "x"\n'


def test_detection(env: Env) -> None:
    assert registry.CONNECTORS["claude_code"].detect(env)
    assert not registry.CONNECTORS["kiro_cli"].detect(env)
    assert not registry.CONNECTORS["codex"].detect(env)
    assert "claude_code" in registry.detected(env)


def test_all_written_files_stay_ascii(env: Env) -> None:
    claude_code.connect(env, scope="user", dry_run=False)
    kiro_cli.connect(env, scope="user", dry_run=False)
    kiro_crew.connect(env, scope="user", dry_run=False)
    cursor.connect(env, scope="user", dry_run=False)
    codex.connect(env, scope="user", dry_run=False)
    for root, _, files in os.walk(env.user_home):
        if "/.git" in root or "/cache/" in root:
            continue
        for name in files:
            (Path(root) / name).read_bytes().decode("ascii")
