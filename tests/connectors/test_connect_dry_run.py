"""``connect --dry-run`` before ``init`` lists exactly what ``connect`` then writes (P0-8).

A fresh user with a 120-character HOME (so the sockets live in the short directory, ADR
0006 amendment) runs ``connect --dry-run --tools``-style for Claude Code, Kiro CLI and
Kiro Crew with no daemon, then ``init --no-connect`` and a real ``connect`` in presence
test mode. Every file under HOME that ``connect`` creates, changes or removes outside
``$KREWKAL_HOME`` is in the dry run, nothing else changes, and each planned SHA-256
matches the bytes written. Claude Code's own plugin cache is written by the ``claude
plugin ...`` commands, which the dry run names; a stand-in ``claude`` logs them.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from krewkal.core.paths import KrewkalHome
from krewkal.core.presence.testmode import write_marker
from tests.e2e.journey import Journey, World, stop_daemon

TOOLS = ("claude", "kiro", "kirocrew")
HOME_LENGTH = 120

FAKE_CLAUDE = """#!{python}
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with open({log!r}, "a", encoding="utf-8") as fh:
    fh.write(" ".join(args) + "\\n")
plugins = Path(os.environ["HOME"]) / ".claude" / "plugins"
known = plugins / "known_marketplaces.json"
if args == ["--version"]:
    print("2.1.400 (Claude Code)")
elif args[:3] == ["plugin", "marketplace", "add"]:
    plugins.mkdir(parents=True, exist_ok=True)
    known.write_text(json.dumps({{"krewkal-local": {{"installLocation": args[3]}}}}))
elif args[:2] == ["plugin", "install"]:
    where = json.loads(known.read_text())["krewkal-local"]["installLocation"]
    doc = json.loads((Path(where) / ".claude-plugin" / "marketplace.json").read_text())
    sha = doc["plugins"][0]["source"]["sha"]
    entry = {{"gitCommitSha": sha, "installPath": str(plugins / "cache" / sha)}}
    (plugins / "installed_plugins.json").write_text(
        json.dumps({{"version": 2, "plugins": {{args[2]: [entry]}}}})
    )
"""


@contextmanager
def long_world() -> Iterator[tuple[World, Path]]:
    """A temp user whose HOME path is exactly ``HOME_LENGTH`` characters."""
    base = Path(tempfile.mkdtemp(prefix="kkdr", dir="/tmp"))
    prefix = str(base / "u") + "/"
    home = Path(prefix + "h" * (HOME_LENGTH - len(prefix)))
    world = World(
        base=base,
        home=home,
        kk_home=home / ".krewkal",
        workspace=Path(os.path.realpath(base / "ws")),
    )
    home.mkdir(parents=True, mode=0o700)
    world.kk_home.mkdir(mode=0o700)
    world.workspace.mkdir()
    (home / ".kiro" / "crew").mkdir(parents=True)  # Kiro Crew's default home
    write_marker(world.home, world.kk_home)
    fake_bin = base / "bin"
    fake_bin.mkdir()
    log = base / "claude-calls.log"
    claude = fake_bin / "claude"
    claude.write_text(FAKE_CLAUDE.format(python=sys.executable, log=str(log)))
    claude.chmod(claude.stat().st_mode | stat.S_IXUSR)
    world.env = {
        "PATH": f"{fake_bin}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(home),
        "KREWKAL_HOME": str(world.kk_home),
        "KREWKAL_TEST_PRESENCE": "ok",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "LANG": "C",
    }
    try:
        yield world, log
    finally:
        stop_daemon(world)
        shutil.rmtree(base, ignore_errors=True)
        with contextlib.suppress(OSError):  # only when empty: never another home's sockets
            KrewkalHome(world.kk_home).socket_dir.parent.rmdir()


def snapshot(home: Path, skip: Path) -> dict[str, str]:
    """SHA-256 of every file under ``home``, outside ``skip``."""
    found: dict[str, str] = {}
    for root, dirs, files in os.walk(home):
        dirs[:] = [d for d in dirs if Path(root, d) != skip]
        for name in files:
            path = Path(root, name)
            found[str(path)] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def changes_of(result: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    return {r["tool"]: r.get("changes", []) for r in result["results"]}


def test_dry_run_before_init_matches_what_connect_writes() -> None:
    with long_world() as (world, log):
        assert len(str(world.home)) == HOME_LENGTH
        assert KrewkalHome(world.kk_home).short_sockets
        j = Journey(world, krewkal=[sys.executable, "-m", "krewkal"], python=sys.executable)

        # Before init: no daemon, no store, no presence.
        dry = j.cli("--json", "connect", "--dry-run", *TOOLS)
        assert dry.returncode == 0, dry.stdout + dry.stderr
        assert "Traceback" not in dry.stderr
        planned = json.loads(dry.stdout)
        assert planned["dry_run"] is True
        assert all(r["ok"] for r in planned["results"]), planned
        assert not (world.kk_home / "connectors").exists()
        text = j.cli("connect", "--dry-run", *TOOLS)
        assert "Dry run: nothing was changed." in text.stdout

        init = j.cli("init", "--no-service", "--insecure-file-keys", "--no-connect")
        assert init.returncode == 0, init.stdout + init.stderr
        doctor = j.cli("doctor")
        assert "fail " not in doctor.stdout, doctor.stdout

        before = snapshot(world.home, world.kk_home)
        log.write_text("")
        real = j.cli("--json", "connect", *TOOLS)
        assert real.returncode == 0, real.stdout + real.stderr
        after = snapshot(world.home, world.kk_home)
        connected = json.loads(real.stdout)

        # Same tools, same files, same actions; the same planned content except the
        # Claude Code pin, which only exists once the plugin is committed.
        plan, done = changes_of(planned), changes_of(connected)
        assert plan.keys() == done.keys() == {"claude_code", "kiro_cli", "kiro_crew"}
        for tool, items in plan.items():
            assert [(c["path"], c["action"]) for c in items] == [
                (c["path"], c["action"]) for c in done[tool]
            ], tool
            if tool != "claude_code":
                assert items == done[tool], tool

        kk = str(world.kk_home) + os.sep
        plugins = str(world.home / ".claude" / "plugins") + os.sep
        changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
        by_tool_cli = {p for p in changed if p.startswith(plugins)}
        file_changes = [
            c
            for items in plan.values()
            for c in items
            if c["action"] in ("create", "update", "remove") and not c["path"].startswith(kk)
        ]
        assert changed - by_tool_cli == {c["path"] for c in file_changes}
        for change in file_changes:
            if change["detail"].startswith("sha256:"):
                assert after[change["path"]] == change["detail"], change["path"]
        # Files planned inside $KREWKAL_HOME (the Claude Code plugin and marketplace) exist.
        for items in plan.values():
            for change in items:
                if change["path"].startswith(kk) and change["action"] == "create":
                    assert Path(change["path"]).exists(), change["path"]

        # The only other writes come from the claude commands the dry run names.
        assert by_tool_cli
        runs = [c["detail"] for c in plan["claude_code"] if c["action"] == "run"]
        calls = [line for line in log.read_text().splitlines() if line.startswith("plugin ")]
        assert runs
        assert calls
        assert all(any(call.startswith(r) for r in runs) for call in calls), (runs, calls)
        assert all(any(call.startswith(r) for call in calls) for r in runs), (runs, calls)
