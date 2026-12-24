"""ADR 0031a: the policy hook never fails closed outside a governed workspace.

With the daemon down, slow or answering garbage, a hook call from a folder with no applied
policy at or above it is allowed, after the always-on self-protection check runs inside
the shim. A governed workspace keeps fail-closed. Kill files keep priority everywhere.
"""

from __future__ import annotations

import io
import itertools
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from krewkal.connectors.shim import main as shim
from krewkal.connectors.shim import render
from krewkal.core import governed
from krewkal.core.runs import root_sha256
from krewkal.policy import self_protection
from krewkal.policy.policy_file import POLICY_REL_PATH, STARTER_POLICY
from tests.core.core_helpers import MemorySecrets
from tests.presence.presence_helpers import (
    Env,
    client,
    dispatch,
    make_daemon,
    run_shim,
    serving,
)


def _call(env: Env, tool: str, raw: str, payload: dict[str, Any]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    args = [tool, raw, "--home", str(env.kk_home.root), "--path", "policy"]
    data = json.dumps(payload).encode()
    code = shim.run(args, io.BytesIO(data), out, err, {"HOME": str(env.home)})
    return code, out.getvalue(), err.getvalue()


def _blocked(tool: str, code: int, out: str, err: str) -> bool:
    """Whether the tool would block the call on this answer (hook-events.md section 5)."""
    if code == 2:
        return True
    if not out:
        return False
    body = json.loads(out)
    if tool == "cursor":
        return bool(body.get("permission") != "allow")
    decision = body.get("hookSpecificOutput", {}).get("permissionDecision")
    return bool(decision == "deny")


def _deny_text(tool: str, out: str, err: str) -> str:
    if tool == "cursor":
        return str(json.loads(out)["agent_message"])
    if out:
        return str(json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"])
    return err


def _mixed_calls(ws: Path) -> list[tuple[str, str, dict[str, Any]]]:
    """Everyday read and write calls across the hooked tools, none touching KrewKal."""
    commands = [
        "git grep -n TODO",
        "git status",
        "ls -la",
        "npm test",
        "rm -rf build",
        "echo hello > notes.txt",
        "python -m pytest -q",
        "sed -i '' s/a/b/ src/app.py",
        "cat README.md | head",
        "git commit -am wip",
    ]
    files = [str(ws / "src" / f"m{i}.py") for i in range(5)]
    out: list[tuple[str, str, dict[str, Any]]] = []
    for cmd in commands:
        base = {"session_id": "s", "cwd": str(ws), "hook_event_name": "PreToolUse"}
        out.append(
            (
                "claude_code",
                "PreToolUse",
                {**base, "tool_name": "Bash", "tool_input": {"command": cmd}},
            )
        )
        out.append(
            ("codex", "PreToolUse", {**base, "tool_name": "Bash", "tool_input": {"command": cmd}})
        )
        out.append(
            (
                "kiro_cli",
                "PreToolUse",
                {**base, "tool_name": "execute_bash", "tool_input": {"command": cmd}},
            )
        )
        out.append(
            (
                "cursor",
                "beforeShellExecution",
                {
                    "command": cmd,
                    "cwd": str(ws),
                    "conversation_id": "c",
                    "workspace_roots": [str(ws)],
                },
            )
        )
    for path in files:
        base = {"session_id": "s", "cwd": str(ws), "hook_event_name": "PreToolUse"}
        out.append(
            (
                "claude_code",
                "PreToolUse",
                {
                    **base,
                    "tool_name": "Write",
                    "tool_input": {"file_path": path, "content": "x = 1\n"},
                },
            )
        )
        out.append(
            (
                "claude_code",
                "PreToolUse",
                {
                    **base,
                    "tool_name": "Edit",
                    "tool_input": {"file_path": path, "old_string": "1", "new_string": "2"},
                },
            )
        )
        out.append(
            (
                "claude_code",
                "PreToolUse",
                {**base, "tool_name": "Read", "tool_input": {"file_path": path}},
            )
        )
        out.append(
            (
                "claude_code",
                "PreToolUse",
                {**base, "tool_name": "mcp__git__log", "tool_input": {"path": path}},
            )
        )
        out.append(
            (
                "cursor",
                "preToolUse",
                {
                    "cwd": str(ws),
                    "conversation_id": "c",
                    "workspace_roots": [str(ws)],
                    "tool_name": "Write",
                    "tool_input": {"file_path": path},
                },
            )
        )
        out.append(
            (
                "cursor",
                "beforeReadFile",
                {
                    "file_path": path,
                    "content": "x",
                    "conversation_id": "c",
                    "workspace_roots": [str(ws)],
                },
            )
        )
    return out


# -- (a) daemon stopped, no applied policy above cwd: 200 mixed calls, 0 blocks -----------


def test_ungoverned_daemon_down_200_mixed_calls_never_block(env: Env) -> None:
    calls = _mixed_calls(env.workspace)
    blocks = []
    for tool, raw, payload in itertools.islice(itertools.cycle(calls), 200):
        code, out, err = _call(env, tool, raw, payload)
        if _blocked(tool, code, out, err):
            blocks.append((tool, raw, payload, code, out, err))
    assert blocks == []
    log = (env.kk_home.logs_dir / "shim.log").read_text()
    assert log.count("ungoverned, allowed") == 200
    assert "fail-closed" not in log


def test_ungoverned_daemon_down_through_the_real_shim_process(env: Env) -> None:
    """The same, as hooks run it (``python -I``), for a sample of the calls."""
    for tool, raw, payload in _mixed_calls(env.workspace)[::7]:
        proc = run_shim(env, tool, raw, "policy", payload)
        assert not _blocked(tool, proc.returncode, proc.stdout, proc.stderr), (tool, payload)


# -- (c) ungoverned, daemon stopped: self-protection still denies -------------------------


def _protected_calls(env: Env) -> list[tuple[str, str, dict[str, Any]]]:
    ws, home, kk = str(env.workspace), str(env.home), str(env.kk_home.root)
    base = {"session_id": "s", "cwd": ws, "hook_event_name": "PreToolUse"}
    settings = os.path.join(home, ".claude", "settings.json")
    return [
        (
            "claude_code",
            "PreToolUse",
            {**base, "tool_name": "Write", "tool_input": {"file_path": settings, "content": "{}"}},
        ),
        (
            "claude_code",
            "PreToolUse",
            {
                **base,
                "tool_name": "Edit",
                "tool_input": {
                    "file_path": "~/.claude/settings.json",
                    "old_string": "a",
                    "new_string": "b",
                },
            },
        ),
        (
            "claude_code",
            "PreToolUse",
            {
                **base,
                "tool_name": "Edit",
                "tool_input": {
                    "file_path": os.path.join(kk, "config.toml"),
                    "old_string": "a",
                    "new_string": "b",
                },
            },
        ),
        (
            "claude_code",
            "PreToolUse",
            {
                **base,
                "tool_name": "Write",
                "tool_input": {
                    "file_path": os.path.join(ws, ".krewkal", "policy.yml"),
                    "content": "x",
                },
            },
        ),
        (
            "claude_code",
            "PreToolUse",
            {
                **base,
                "tool_name": "Read",
                "tool_input": {"file_path": os.path.join(kk, "store", "krewkal.db")},
            },
        ),
        (
            "claude_code",
            "PreToolUse",
            {**base, "tool_name": "Bash", "tool_input": {"command": "krewkal approve apr_1"}},
        ),
        (
            "claude_code",
            "PreToolUse",
            {**base, "tool_name": "Bash", "tool_input": {"command": "krewkal policy apply"}},
        ),
        (
            "claude_code",
            "PreToolUse",
            {**base, "tool_name": "Bash", "tool_input": {"command": "rm -rf ~/.krewkal"}},
        ),
        (
            "claude_code",
            "PermissionRequest",
            {
                **base,
                "hook_event_name": "PermissionRequest",
                "tool_name": "Bash",
                "tool_input": {"command": "krewkal run resume"},
            },
        ),
        (
            "codex",
            "PreToolUse",
            {**base, "tool_name": "Bash", "tool_input": {"command": "krewkal uninstall"}},
        ),
        (
            "kiro_cli",
            "PreToolUse",
            {
                **base,
                "tool_name": "execute_bash",
                "tool_input": {"command": "krewkal connect claude"},
            },
        ),
        (
            "cursor",
            "beforeShellExecution",
            {
                "command": "krewkal judge on",
                "cwd": ws,
                "conversation_id": "c",
                "workspace_roots": [ws],
            },
        ),
        (
            "cursor",
            "preToolUse",
            {
                "cwd": ws,
                "conversation_id": "c",
                "workspace_roots": [ws],
                "tool_name": "Write",
                "tool_input": {"file_path": settings},
            },
        ),
        (
            "cursor",
            "beforeReadFile",
            {
                "file_path": os.path.join(kk, "store", "krewkal.db"),
                "content": "",
                "conversation_id": "c",
                "workspace_roots": [ws],
            },
        ),
    ]


def test_ungoverned_daemon_down_self_protection_still_denies(env: Env) -> None:
    for tool, raw, payload in _protected_calls(env):
        code, out, err = _call(env, tool, raw, payload)
        assert _blocked(tool, code, out, err), (tool, payload)
        text = _deny_text(tool, out, err)
        assert self_protection.REASON[:40] in text, (tool, payload, text)
        assert render.FAIL_CLOSED_REASON not in text
    log = (env.kk_home.logs_dir / "shim.log").read_text()
    assert log.count("ungoverned, self-protection deny") == len(_protected_calls(env))


def test_ungoverned_team_inbox_write_is_still_denied(env: Env) -> None:
    inbox = os.path.join(str(env.home), ".claude", "teams", "t", "inboxes", "a.json")
    payload = {
        "session_id": "s",
        "cwd": str(env.workspace),
        "tool_name": "Write",
        "tool_input": {"file_path": inbox, "content": "x"},
    }
    _code, out, err = _call(env, "claude_code", "PreToolUse", payload)
    assert _deny_text("claude_code", out, err) == self_protection.INBOX_REASON


def test_ungoverned_kill_switch_still_denies(env: Env) -> None:
    env.kk_home.kill_file.write_text("")
    payload = {
        "session_id": "s",
        "cwd": str(env.workspace),
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    }
    _code, out, err = _call(env, "claude_code", "PreToolUse", payload)
    assert render.KILL_REASON in _deny_text("claude_code", out, err)


def test_payloads_that_cannot_be_checked_fail_closed_everywhere(env: Env) -> None:
    args = ["claude_code", "PreToolUse", "--home", str(env.kk_home.root), "--path", "policy"]
    for data in (b"", b"   ", b"{not json", b"[1]", b"{" + b" " * (1 << 20) + b"}"):
        err = io.StringIO()
        code = shim.run(args, io.BytesIO(data), io.StringIO(), err, {"HOME": str(env.home)})
        assert code == 2
        assert render.FAIL_CLOSED_REASON in err.getvalue()


# -- (d) governed workspace, daemon stopped: blocked ---------------------------------------


def test_policy_apply_marks_the_workspace_and_daemon_down_then_fails_closed(env: Env) -> None:
    daemon = make_daemon(env)
    policy = env.workspace / POLICY_REL_PATH
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(STARTER_POLICY, encoding="utf-8")
    sub = env.workspace / "src" / "deep"
    sub.mkdir(parents=True)
    with serving(daemon):
        assert governed.lookup(str(env.kk_home.root), str(sub)) == ("ungoverned", None)
        dispatch(
            daemon,
            "policy.apply",
            {"workspace": str(env.workspace), "client": client("cli")},
        )
    assert governed.lookup(str(env.kk_home.root), str(sub)) == ("governed", str(env.workspace))
    for tool, raw, payload in _mixed_calls(sub)[::5]:
        code, out, err = _call(env, tool, raw, payload)
        assert _blocked(tool, code, out, err), (tool, payload)
        if tool != "cursor":
            assert render.FAIL_CLOSED_REASON in err
    log = (env.kk_home.logs_dir / "shim.log").read_text()
    assert f"fail-closed (governed workspace {env.workspace})" in log
    assert "ungoverned" not in log
    # A sibling folder with no policy is still not blocked.
    other = env.base / "other"
    other.mkdir()
    payload = {
        "session_id": "s",
        "cwd": str(other),
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    }
    assert _call(env, "claude_code", "PreToolUse", payload) == (0, "", "")


def test_a_home_with_a_store_but_no_markers_fails_closed(env: Env) -> None:
    """A home from before markers whose daemon has not started since: ``unknown``."""
    daemon = make_daemon(env)
    with serving(daemon):
        pass
    shutil.rmtree(env.kk_home.root / governed.DIR_NAME)
    assert governed.lookup(str(env.kk_home.root), str(env.workspace)) == ("unknown", None)
    payload = {
        "session_id": "s",
        "cwd": str(env.workspace),
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    }
    code, _out, err = _call(env, "claude_code", "PreToolUse", payload)
    assert code == 2
    assert render.FAIL_CLOSED_REASON in err
    assert "fail-closed (governance unknown)" in (env.kk_home.logs_dir / "shim.log").read_text()


def test_daemon_start_writes_markers_for_policies_applied_before(env: Env) -> None:
    secrets = MemorySecrets()
    with serving(make_daemon(env, secrets=secrets), env.workspace):
        pass
    shutil.rmtree(env.kk_home.root / governed.DIR_NAME)
    with serving(make_daemon(env, secrets=secrets)) as again:
        assert root_sha256(str(env.workspace)) in again.store.approved_roots()
    marker = (
        env.kk_home.root / governed.DIR_NAME / governed.marker_name(root_sha256(str(env.workspace)))
    )
    assert marker.is_file()
    assert (marker.stat().st_mode & 0o777) == 0o600
    assert ((env.kk_home.root / governed.DIR_NAME).stat().st_mode & 0o777) == 0o700


def test_markers_are_protected_paths(env: Env) -> None:
    marker = os.path.join(str(env.kk_home.root), governed.DIR_NAME, "0" * 64)
    places = self_protection.default_places(str(env.kk_home.root), None)
    assert self_protection.protected_path(marker, places)


# -- the marker module ------------------------------------------------------------------


def test_lookup_states(tmp_path: Path) -> None:
    home = str(tmp_path / "kk")
    ws = tmp_path / "ws" / "a" / "b"
    ws.mkdir(parents=True)
    root = os.path.realpath(tmp_path / "ws")
    assert governed.lookup(home, str(ws)) == ("ungoverned", None)
    governed.write_marker(home, root_sha256(root))
    assert governed.lookup(home, str(ws)) == ("governed", root)
    assert governed.lookup(home, str(tmp_path)) == ("ungoverned", None)
    assert governed.sync(home, [root_sha256(root)]) == 0
    with pytest.raises(ValueError, match="not a root hash"):
        governed.marker_name("sha256:../../etc")


def test_sync_on_a_new_home_writes_every_marker_at_once(tmp_path: Path) -> None:
    home = tmp_path / "kk"
    home.mkdir()
    hashes = [root_sha256(f"/w/{i}") for i in range(3)]
    assert governed.sync(str(home), hashes) == 3
    names = sorted(p.name for p in (home / governed.DIR_NAME).iterdir())
    assert names == sorted(governed.marker_name(h) for h in hashes)
    assert [p.name for p in home.iterdir()] == [governed.DIR_NAME]


# -- latency ----------------------------------------------------------------------------


def test_fallback_path_latency(env: Env) -> None:
    """Daemon down, ungoverned: process start to answer. Fails only past the policy
    timeout; the target is the existing budget (decision.md section 8)."""
    payload = json.dumps(
        {
            "session_id": "b",
            "cwd": str(env.workspace),
            "tool_name": "Bash",
            "tool_input": {"command": "npm test"},
        }
    ).encode()
    cmd = [
        sys.executable,
        "-I",
        "-m",
        "krewkal.connectors.shim",
        "claude_code",
        "PreToolUse",
        "--home",
        str(env.kk_home.root),
        "--path",
        "policy",
    ]
    times = []
    for _ in range(20):
        started = time.perf_counter()
        proc = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            env=env.environ(),
            cwd=env.workspace,
            check=False,
        )
        times.append((time.perf_counter() - started) * 1000)
        assert proc.returncode == 0, proc.stderr
    p95 = sorted(times)[max(0, round(0.95 * len(times)) - 1)]
    print(f"fallback p50 {statistics.median(times):.1f} ms, p95 {p95:.1f} ms")
    assert p95 < shim.POLICY_TIMEOUT_S * 1000


def test_usual_path_imports_no_fallback_modules() -> None:
    """The fallback modules load only when the daemon gave no answer (ADR 0031a, cost)."""
    code = (
        "import sys, krewkal.connectors.shim.main; "
        "print(sorted(m for m in ('krewkal.core.governed', 'krewkal.policy.self_protection') "
        "if m in sys.modules))"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "[]"


# -- (b) load: >=2x cores busy, 10 concurrent clients, ungoverned: 0 blocks ---------------


@pytest.mark.load
@pytest.mark.skipif(
    not os.environ.get("KREWKAL_LOAD_TEST"), reason="set KREWKAL_LOAD_TEST=1 (trial host)"
)
def test_ungoverned_under_load_never_blocks(env: Env) -> None:
    """KREWKAL_LOAD_SECONDS (default 600) of 10 concurrent shim clients while every core
    is oversubscribed twice (``stress-ng`` if installed, else busy Python processes)."""
    seconds = float(os.environ.get("KREWKAL_LOAD_SECONDS", "600"))
    workers = 2 * (os.cpu_count() or 2)
    stress = shutil.which("stress-ng")
    if stress:
        argv = [stress, "--cpu", str(workers), "--timeout", f"{int(seconds) + 30}s"]
        load = [subprocess.Popen(argv)]
    else:
        spin = f"import time\nend = time.time() + {seconds + 30}\nwhile time.time() < end: pass\n"
        load = [subprocess.Popen([sys.executable, "-c", spin]) for _ in range(workers)]
    calls = _mixed_calls(env.workspace)
    deadline = time.monotonic() + seconds

    def client_loop(offset: int) -> tuple[int, int]:
        done = blocked = 0
        for tool, raw, payload in itertools.islice(itertools.cycle(calls), offset, None):
            if time.monotonic() >= deadline:
                break
            proc = run_shim(env, tool, raw, "policy", payload)
            done += 1
            blocked += _blocked(tool, proc.returncode, proc.stdout, proc.stderr)
        return done, blocked

    try:
        with ThreadPoolExecutor(10) as pool:
            results = list(pool.map(client_loop, range(10)))
    finally:
        for proc in load:
            proc.kill()
            proc.wait()
    total = sum(r[0] for r in results)
    assert total > 0
    assert sum(r[1] for r in results) == 0
