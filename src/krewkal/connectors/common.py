"""Shared pieces of the tool connectors (docs/contracts/cli.md ``connect``, hook-events.md).

A connector writes a tool's hook settings so that the tool runs the hook shim
(``python -I -m krewkal hook <tool> <event> --home <home> --path <path>``) on the events
listed in hook-events.md section 3. Rules every connector follows:

- It only adds or removes its own entries. An entry is KrewKal's when its command runs
  ``-m krewkal hook`` (or, for files KrewKal creates whole, when the file is KrewKal's).
  Other entries and unknown keys in a tool's file are kept as they are.
- A file that exists and is not valid JSON is never overwritten: the connect fails and
  says which file to fix.
- Before every change to a file that already exists, a copy goes to
  ``$KREWKAL_HOME/connectors/backups/`` under a name no later copy reuses.
- A settings file that is a symbolic link is written through the link.
- The connector state (which tools are connected, at what scope, and anything a
  disconnect must restore) lives in ``$KREWKAL_HOME/connectors/state.json``.

These functions run inside the daemon after the presence check (local-api.md section 3:
the CLI never writes tool settings itself), and in ``--dry-run`` they only describe the
edits.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from krewkal.core.paths import atomic_write

SHIM_MARKER = "-m krewkal hook "
#: Policy hooks get a short explicit timeout; the shim answers well inside it.
POLICY_TIMEOUT_S = 10
OBSERVE_TIMEOUT_S = 5
CONTEXT_TIMEOUT_S = 10
LEVEL_GUARDED = "guarded"
LEVEL_ADVISORY = "advisory"
LEVEL_NONE = "not connected"


class ConnectorError(Exception):
    """A connect or disconnect step could not be done. The message is shown to the person."""


@dataclass(frozen=True)
class Env:
    """Everything a connector needs to know about the machine it writes to."""

    user_home: Path
    kk_home: Path
    python: str
    """Interpreter the hooks run the shim with (the daemon's own, run with ``-I``)."""
    bins: Mapping[str, str] = field(default_factory=dict)
    """Absolute paths of tool binaries found by the CLI on the person's PATH."""
    workspace: Path | None = None
    kirocrew_home: Path | None = None
    mcp: bool = False
    """Write MCP server entries too. Only when ``krewkal mcp`` exists in this build."""
    runner: Callable[[Sequence[str], Mapping[str, str], Path | None], Result] | None = None

    @property
    def state_dir(self) -> Path:
        """Where connector files and state live."""
        return self.kk_home / "connectors"

    def bin(self, name: str) -> str | None:
        """The absolute path of a tool binary, if the CLI found one."""
        value = self.bins.get(name)
        return value if value else None


@dataclass(frozen=True)
class Result:
    """A finished subprocess."""

    code: int
    stdout: str
    stderr: str


@dataclass
class Change:
    """One edit or command, for the person and the record."""

    path: str
    action: str
    """``create``, ``update``, ``remove``, ``restore``, ``run`` or ``skip``."""
    detail: str = ""

    def to_json(self) -> dict[str, str]:
        """JSON form."""
        return {"path": self.path, "action": self.action, "detail": self.detail}


@dataclass
class Check:
    """One doctor finding for one tool."""

    name: str
    status: str
    """``ok``, ``warn`` or ``fail``."""
    detail: str

    def to_json(self) -> dict[str, str]:
        """JSON form."""
        return {"check": self.name, "status": self.status, "detail": self.detail}


def shim_command(env: Env, tool: str, raw_event: str, path: str) -> str:
    """The shell command a tool runs for one hook (hook-events.md section 1)."""
    argv = [
        env.python,
        "-I",
        "-m",
        "krewkal",
        "hook",
        tool,
        raw_event,
        "--home",
        str(env.kk_home),
        "--path",
        path,
    ]
    return " ".join(shlex.quote(a) for a in argv)


def mcp_server_entry(env: Env, tool: str) -> dict[str, Any]:
    """A stdio MCP server entry in the ``{command, args, env}`` shape most tools use."""
    return {
        "command": env.python,
        "args": ["-I", "-m", "krewkal", "mcp", "--tool", tool],
        "env": {"KREWKAL_HOME": str(env.kk_home)},
    }


def is_ours(command: object) -> bool:
    """True for a hook command that runs the KrewKal shim."""
    return isinstance(command, str) and SHIM_MARKER in command


def read_json(path: Path) -> dict[str, Any] | None:
    """The JSON object in ``path``; ``None`` when the file does not exist.

    Raises :class:`ConnectorError` when the file exists but is not a JSON object, so a
    connector never overwrites a file it cannot parse.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConnectorError(f"cannot read {path}: {type(exc).__name__}") from exc
    if not text.strip():
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConnectorError(
            f"{path} is not valid JSON (line {exc.lineno}); fix it and run connect again"
        ) from exc
    if not isinstance(value, dict):
        raise ConnectorError(f"{path} does not hold a JSON object; fix it and run connect again")
    return value


def dump_json(value: Any) -> str:
    """Stable, readable JSON for tool settings files."""
    return json.dumps(value, indent=2, ensure_ascii=True) + "\n"


def sha256_text(text: str) -> str:
    """``sha256:<hex>`` of UTF-8 text."""
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def backup(env: Env, tool: str, path: Path) -> Path | None:
    """Copy a file KrewKal is about to change. Returns the copy.

    Every copy gets its own name: a second change in the same second (a connect followed
    at once by a disconnect, or two files with the same name) never replaces an earlier
    copy, so the person's original file is always among the backups.
    """
    if not path.is_file():
        return None
    target_dir = env.state_dir / "backups" / tool
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = target_dir / f"{path.name}.{stamp}"
    counter = 1
    while target.exists():
        target = target_dir / f"{path.name}.{stamp}.{counter}"
        counter += 1
    shutil.copy2(path, target)
    os.chmod(target, 0o600)
    return target


def write_text(path: Path, text: str, *, mode: int = 0o644) -> None:
    """Write a tool's settings file, keeping its current mode when it has one.

    A settings file that is a symbolic link (dotfile managers link them into a repo) is
    written through the link, so the link and its target both stay in place.
    """
    if path.is_symlink():
        path = Path(os.path.realpath(path))
    with contextlib.suppress(OSError):
        mode = path.stat().st_mode & 0o777
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, text, mode=mode)


def apply_json(  # noqa: PLR0913 - keyword-only options
    env: Env,
    tool: str,
    path: Path,
    edit: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    dry_run: bool,
    remove_when_empty: bool = False,
) -> Change | None:
    """Read ``path``, apply ``edit``, and write the result if it changed.

    ``edit`` gets a copy of the current object (``{}`` for a missing file) and returns the
    new object, or ``None`` to delete the file (only used for files KrewKal owns).
    """
    current = read_json(path)
    before = dump_json(current) if current is not None else None
    updated = edit(json.loads(json.dumps(current)) if current is not None else {})
    if updated is None or (remove_when_empty and not _has_content(updated)):
        if current is None:
            return None
        if not dry_run:
            backup(env, tool, path)
            path.unlink(missing_ok=True)
        return Change(str(path), "remove")
    after = dump_json(updated)
    if after == before:
        return None
    if not dry_run:
        backup(env, tool, path)
        write_text(path, after)
    return Change(str(path), "create" if current is None else "update", sha256_text(after))


def _has_content(value: dict[str, Any]) -> bool:
    for item in value.values():
        if isinstance(item, dict | list) and not item:
            continue
        return True
    return False


def default_runner(argv: Sequence[str], env: Mapping[str, str], cwd: Path | None) -> Result:
    """Run a tool's own CLI with a time limit. Never raises for a non-zero exit."""
    try:
        proc = subprocess.run(  # noqa: S603 - absolute tool path chosen by the person
            list(argv),
            env=dict(env),
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return Result(127, "", f"{type(exc).__name__}: {exc}")
    return Result(proc.returncode, proc.stdout, proc.stderr)


def run_tool(env: Env, argv: Sequence[str], *, cwd: Path | None = None) -> Result:
    """Run a tool CLI in the person's home with telemetry and auto-update off."""
    tool_env = {
        "HOME": str(env.user_home),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"),
        "USER": os.environ.get("USER", ""),
        "LANG": os.environ.get("LANG", "C"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),  # noqa: S108 - fallback only
        "DISABLE_TELEMETRY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "KIRO_DISABLE_TELEMETRY": "1",
    }
    for name in ("CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME"):
        if name in os.environ:
            tool_env[name] = os.environ[name]
    runner = env.runner or default_runner
    return runner(argv, tool_env, cwd or env.user_home)


def tool_version(env: Env, name: str, args: Sequence[str] = ("--version",)) -> str | None:
    """First line of ``<tool> --version``, or ``None``."""
    exe = env.bin(name)
    if exe is None:
        return None
    result = run_tool(env, [exe, *args])
    if result.code != 0:
        return None
    lines = (result.stdout or result.stderr).strip().splitlines()
    return lines[0][:80] if lines else None


def strip_ours_from_matchers(groups: Any) -> list[Any]:
    """Remove KrewKal commands from Claude-style ``[{matcher, hooks: [...]}]`` lists."""
    kept: list[Any] = []
    if not isinstance(groups, list):
        return kept
    for group in groups:
        if not isinstance(group, dict):
            kept.append(group)
            continue
        hooks = group.get("hooks")
        if not isinstance(hooks, list):
            kept.append(group)
            continue
        others = [h for h in hooks if not (isinstance(h, dict) and is_ours(h.get("command")))]
        if others:
            kept.append({**group, "hooks": others})
        elif not hooks:
            kept.append(group)
    return kept


def count_ours(value: Any) -> int:
    """How many KrewKal shim commands appear anywhere in a JSON value."""
    if isinstance(value, dict):
        return sum(count_ours(v) for v in value.values())
    if isinstance(value, list):
        return sum(count_ours(v) for v in value)
    return 1 if is_ours(value) else 0
