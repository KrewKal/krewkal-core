"""Shared helpers for the presence, shim, engine and daemon tests.

Every test runs in a short temporary directory under /tmp (Unix socket paths are limited
to about 100 bytes) with ``HOME`` and ``KREWKAL_HOME`` pointing inside it. No test reads or
writes the person's real home, tool settings or keychain.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from krewkal.core.paths import KrewkalHome
from krewkal.core.presence.service import MemorySink, PresenceService
from krewkal.core.presence.testmode import write_marker
from krewkal.daemon.api import Daemon
from krewkal.daemon.server import DaemonServer

ROOT = Path(__file__).resolve().parent.parent.parent
CONTRACTS = ROOT / "docs" / "contracts"
FIXTURES = ROOT / "tests" / "fixtures" / "hooks"
SRC = ROOT / "src"


def _registry() -> Registry[Any]:
    schemas = [json.loads(p.read_text()) for p in sorted(CONTRACTS.glob("*.schema.json"))]
    return Registry().with_resources(
        (s["$id"], Resource.from_contents(s, default_specification=DRAFT202012)) for s in schemas
    )


REGISTRY = _registry()


def validator(stem: str) -> Draft202012Validator:
    """A validator for ``docs/contracts/<stem>.schema.json``."""
    schema = json.loads((CONTRACTS / f"{stem}.schema.json").read_text())
    return Draft202012Validator(schema, registry=REGISTRY)


def schema_errors(stem: str, value: Any) -> list[str]:
    """Validation messages, empty when ``value`` is valid."""
    return [e.message for e in validator(stem).iter_errors(value)]


@dataclass
class Env:
    """One test's temporary world."""

    base: Path
    home: Path
    kk_home: KrewkalHome
    workspace: Path

    def environ(self, **extra: str) -> dict[str, str]:
        """Environment for a subprocess: temp HOME and KREWKAL_HOME, nothing from ours."""
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.home),
            "KREWKAL_HOME": str(self.kk_home.root),
            "PYTHONPATH": str(SRC),
            "LANG": "C",
        }
        env.update(extra)
        return env


@contextmanager
def temp_env() -> Iterator[Env]:
    """Create the temp world; remove it afterwards."""
    base = Path(tempfile.mkdtemp(prefix="kk", dir="/tmp"))
    try:
        home = base / "h"
        home.mkdir(mode=0o700)
        kk = KrewkalHome(home / ".krewkal")
        kk.ensure()
        workspace = base / "ws"
        workspace.mkdir()
        write_marker(home, kk.root)
        yield Env(base, home, kk, Path(os.path.realpath(workspace)))
    finally:
        shutil.rmtree(base, ignore_errors=True)


class StepClock:
    """A clock tests can move."""

    def __init__(self, start: datetime | None = None) -> None:
        self.value = start or datetime.now(UTC)

    def now(self) -> datetime:
        """The current test time."""
        return self.value

    def advance(self, delta: timedelta) -> None:
        """Move forward."""
        self.value += delta


def make_daemon(env: Env, clock: StepClock | None = None) -> Daemon:
    """An in-process daemon using test-mode presence (rules in ``testmode``)."""
    records = MemorySink()
    presence = PresenceService(home=env.kk_home.root, records=records, provider=None)
    daemon = Daemon(
        home=env.kk_home,
        presence=presence,
        records=records,
        user_home=str(env.home),
    )
    if clock is not None:
        daemon.clock = clock
    return daemon


@contextmanager
def serving(daemon: Daemon) -> Iterator[DaemonServer]:
    """Serve both sockets in background threads."""
    server = DaemonServer(daemon.home, daemon)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def write_task(env: Env, name: str = "tasks/build.code-task.md", title: str = "Build it") -> str:
    """Create a task file in the workspace; return its relative path."""
    path = env.workspace / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {title}\n\nDo the work.\n", encoding="utf-8")
    return name


def client(kind: str = "cli") -> dict[str, str]:
    """The ``params.client`` member."""
    return {"kind": kind, "version": "test"}


def run_cli(
    env: Env, args: Sequence[str], *, stdin: str = "", **extra: str
) -> subprocess.CompletedProcess[str]:
    """Run ``python -m krewkal`` in the workspace with the temp environment."""
    return subprocess.run(
        [sys.executable, "-m", "krewkal", *args],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=env.workspace,
        env=env.environ(**extra),
        timeout=60,
        check=False,
    )


def run_shim(
    env: Env, tool: str, raw_event: str, path: str, payload: dict[str, Any] | bytes, **extra: str
) -> subprocess.CompletedProcess[str]:
    """Run the shim the way hooks do: ``python -I -m krewkal.connectors.shim``."""
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "krewkal.connectors.shim",
            tool,
            raw_event,
            "--home",
            str(env.kk_home.root),
            "--path",
            path,
        ],
        input=data,
        capture_output=True,
        cwd=env.workspace,
        env=env.environ(**extra),
        timeout=30,
        check=False,
    )
    return subprocess.CompletedProcess(
        proc.args, proc.returncode, proc.stdout.decode(), proc.stderr.decode()
    )
