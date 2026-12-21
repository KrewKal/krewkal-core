"""``init`` connects tools in one step, ``doctor`` reports levels, ``doctor --fix`` repairs,
``disconnect`` and ``uninstall`` remove everything KrewKal wrote.

Real CLI, daemon and presence test mode in a temporary HOME (see tests/e2e/journey.py).
PATH is cut to the system directories so no real agent tool is found or run; the
connectors tested here (Cursor, Kiro CLI, Kiro Crew, Codex) only write files.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from krewkal.core import rpc
from krewkal.core.presence.testmode import MARKER_NAME
from tests.e2e.journey import Journey, World, temp_world

TOOLS = "cursor,kiro,kirocrew,codex"


def journey(world: World) -> Journey:
    world.env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    world.env["KIROCREW_HOME"] = str(world.base / "crew")
    (world.base / "crew").mkdir(mode=0o700)
    return Journey(world, krewkal=[sys.executable, "-m", "krewkal"], python=sys.executable)


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def records(world: World, record_type: str) -> list[dict[str, Any]]:
    lines = (world.kk_home / "recorder" / "records.jsonl").read_text().splitlines()
    return [r for r in map(json.loads, lines) if r["type"] == record_type]


def test_install_connect_doctor_fix_disconnect_uninstall() -> None:  # noqa: PLR0915 - one story
    with temp_world() as world:
        j = journey(world)
        home = world.home
        init = j.cli("init", "--no-service", "--insecure-file-keys", "--tools", TOOLS)
        assert init.returncode == 0, init.stderr + init.stdout
        assert "cursor: connected, level guarded" in init.stdout
        assert "codex: connected, level guarded" in init.stdout
        assert "not live-tested" in init.stdout
        cursor_hooks = home / ".cursor" / "hooks.json"
        crew_hooks = world.base / "crew" / "hooks.json"
        assert all(h["failClosed"] for h in read(cursor_hooks)["hooks"]["preToolUse"])
        assert (home / ".kiro" / "hooks" / "krewkal.json").exists()
        assert read(home / ".kiro" / "settings" / "cli.json") == {"chat.defaultAgent": "krewkal"}
        assert read(crew_hooks)["hooks"][0]["id"] == "krewkal-pretool"
        assert (home / ".codex" / "hooks.json").exists()
        connected = records(world, "tool.connected")
        assert sorted(r["attrs"]["krewkal.connector.tool"] for r in connected) == [
            "codex",
            "cursor",
            "kiro_cli",
            "kiro_crew",
        ]
        assert all(r["actor"]["kind"] == "person" for r in connected)

        doctor = j.cli("--json", "doctor")
        report = {t["tool"]: t for t in json.loads(doctor.stdout)["tools"]}
        assert {t: report[t]["level"] for t in report} == {
            "cursor": "guarded",
            "kiro_cli": "guarded",
            "kiro_crew": "guarded",
            "codex": "guarded",
        }
        assert report["codex"]["live_tested"] is False

        # A dry run needs no presence and changes nothing.
        marker = home / MARKER_NAME
        held = marker.read_bytes()
        marker.unlink()
        before = cursor_hooks.read_bytes()
        dry = j.cli("connect", "cursor", "--dry-run")
        assert dry.returncode == 0, dry.stderr
        assert "Dry run: nothing was changed." in dry.stdout
        # Without presence, connect changes nothing and exits 4.
        refused = j.cli("connect", "codex", "--scope", "project")
        assert refused.returncode == 4, refused.stdout + refused.stderr
        assert not (world.workspace / ".codex").exists()
        assert cursor_hooks.read_bytes() == before
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(held)

        # Someone strips failClosed: doctor fails, doctor --fix restores it.
        doc = read(cursor_hooks)
        for hook in doc["hooks"]["preToolUse"]:
            hook.pop("failClosed", None)
        cursor_hooks.write_text(json.dumps(doc))
        broken = j.cli("--json", "doctor")
        assert broken.returncode == 1
        cursor_report = next(t for t in json.loads(broken.stdout)["tools"] if t["tool"] == "cursor")
        assert cursor_report["level"] == "advisory"
        fixed = j.cli("--json", "doctor", "--fix")
        assert fixed.returncode == 0, fixed.stdout + fixed.stderr
        assert "cursor" in json.loads(fixed.stdout)["repaired"]
        assert all(h.get("failClosed") for h in read(cursor_hooks)["hooks"]["preToolUse"])

        # Bad binary paths are refused by the daemon.
        with pytest.raises(rpc.RpcError) as refused_bin:
            rpc.call(
                str(world.kk_home / "run" / "krewkald-admin.sock"),
                "connector.connect",
                {"client": {"kind": "cli"}, "tools": ["claude"], "bins": {"claude": "/bin/ls"}},
            )
        assert refused_bin.value.name == "invalid_params"

        out = j.cli("disconnect", "kiro")
        assert out.returncode == 0, out.stderr
        assert not (home / ".kiro" / "hooks" / "krewkal.json").exists()
        assert read(home / ".kiro" / "settings" / "cli.json") == {}

        gone = j.cli("--json", "uninstall")
        assert gone.returncode == 0, gone.stdout + gone.stderr
        result = json.loads(gone.stdout)
        assert result["daemon_stopped"] is True
        assert result["home_removed"] is True
        assert not world.kk_home.exists()
        assert Path(result["record_copy"]).joinpath("records.jsonl").exists()
        assert not cursor_hooks.exists()
        assert read(crew_hooks) == {"hooks": []}
        assert not (home / ".codex" / "hooks.json").exists()
