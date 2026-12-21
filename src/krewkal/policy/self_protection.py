"""Built-in self-protection rules (policy.md section 4.6, threat model X3 and X6).

``builtin.self_protection`` denies an agent:

- writes to ``$KREWKAL_HOME``, to any ``.krewkal/`` directory, and to the hook and MCP
  settings of the tools ``krewkal connect`` manages;
- shell calls to ``krewkal`` admin commands (start, resume, end, approve, policy apply,
  connect, disconnect, uninstall, judge, box, init, doctor --fix, recorder key and anchor
  changes, unscrubbed export);
- shell commands that name a protected path together with a writing command;
- shell commands that stop the daemon and touch tool settings in one call (X3);
- anything that sets ``disableAllHooks`` (X6).

``builtin.team_inbox_write`` denies writes into ``~/.claude/teams/*/inboxes/``.

Creating a kill file is never blocked: anyone, including an agent, may stop a run.

These rules match by path and command name, so a determined agent can evade them on a
user install. The human-presence check is the real control; these rules make the easy
path fail and leave a record.
"""

from __future__ import annotations

import fnmatch
import os
import posixpath
import re
import shlex
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

SELF_PROTECTION = "builtin.self_protection"
TEAM_INBOX = "builtin.team_inbox_write"

REASON = (
    "KrewKal protects its own files, its admin commands and the hook settings of "
    "connected tools. An agent cannot do this; ask the person to do it in their own "
    "terminal."
)
INBOX_REASON = (
    "Writing into another agent's team inbox is blocked. Post on the KrewKal board instead."
)

WRITE_TOOLS = frozenset({"file_write", "file_edit", "file_delete"})
PATH_KEYS = ("file_path", "path", "notebook_path", "target_file", "filePath")

# Paths relative to a home or workspace directory that `krewkal connect` manages.
_SETTINGS_GLOBS = (
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude.json",
    ".mcp.json",
    ".cursor/hooks.json",
    ".cursor/mcp.json",
    ".codex/config.toml",
    ".codex/hooks.json",
    ".codex/hooks/*",
    ".kiro/hooks/*",
    ".kiro/settings/*",
    ".kiro/agents/*",
)
_INBOX_GLOB = ".claude/teams/*/inboxes/*"

# Fragments that mark a shell command as touching a protected location.
_SHELL_PROTECTED = re.compile(
    r"(\.krewkal\b|KREWKAL_HOME|\.claude/settings(\.local)?\.json|\.claude\.json|\.mcp\.json"
    r"|\.cursor/(hooks|mcp)\.json|\.codex/(config\.toml|hooks)|\.kiro/(hooks|settings|agents)"
    r"|/etc/cursor/hooks\.json|Application Support/Cursor/hooks\.json"
    r"|managed-settings\.json|krewkald)"
)
_SHELL_KILL_FILE = re.compile(r"\S*(\.krewkal|KREWKAL_HOME\}?|runs/run_[0-9A-Z]{26})/KILL\b")
_SHELL_WRITES = re.compile(
    r"(>|\btee\b|\bsed\b[^;&|]*\s-i|\bperl\b|\bpython[0-9.]*\b|\bnode\b|\bruby\b|\bcp\b"
    r"|\bmv\b|\brm\b|\brmdir\b|\bln\b|\bchmod\b|\bchown\b|\bchflags\b|\btruncate\b|\bdd\b"
    r"|\binstall\b|\brsync\b|\bunlink\b|\bshred\b|\bpatch\b|\bgit\s+(checkout|restore|apply)"
    r"|\bed\b|\bex\b|\bvim?\b|\bnano\b|\bemacs\b|\bopen\b|\bdefaults\s+write)"
)
_SHELL_STOPS = re.compile(
    r"\b(pkill|kill|killall|launchctl\s+(unload|bootout|stop|remove|disable)"
    r"|systemctl\s+(--user\s+)?(stop|disable|mask|kill))\b"
)
_SETTINGS_FRAGMENT = re.compile(
    r"(\.claude/settings|\.claude\.json|\.cursor/hooks|\.codex/|\.kiro/hooks|managed-settings)"
)
_DISABLE_HOOKS = re.compile(r"disableAllHooks")
_KREWKAL_WORD = re.compile(r"(?<![\w.$-])krewkal(?![\w.-])")
_SEGMENT_END = re.compile(r"[;&|\n`)]|\$\(")

# Options of the krewkal CLI that take a value, so the next token is not a subcommand.
_VALUE_OPTIONS = frozenset({"--home", "--reason", "--port", "-o", "--pin", "--branch"})
_ADMIN_FIRST = frozenset(
    {"approve", "connect", "disconnect", "uninstall", "judge", "box", "init", "resume"}
)


@dataclass(frozen=True)
class Places:
    """The locations self-protection guards for one call."""

    krewkal_home: str
    user_home: str
    workspace: str | None


def _norm(path: str, cwd: str) -> str:
    joined = path if path.startswith("/") else posixpath.join(cwd, path)
    if joined.startswith("~/"):
        return joined
    return posixpath.normpath(joined)


def _expand_home(path: str, user_home: str) -> str:
    if path == "~" or path.startswith("~/"):
        return user_home + path[1:]
    return path


def is_kill_file(path: str, places: Places) -> bool:
    """True for the three kill-file locations (run.md section 4)."""
    if posixpath.basename(path) != "KILL":
        return False
    parent = posixpath.dirname(path)
    if parent == places.krewkal_home or posixpath.basename(parent) == ".krewkal":
        return True
    grand = posixpath.dirname(parent)
    return grand == posixpath.join(places.krewkal_home, "runs")


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _rel_matches(path: str, root: str, globs: tuple[str, ...]) -> bool:
    if not _under(path, root):
        return False
    rel = path[len(root.rstrip("/")) + 1 :]
    return any(fnmatch.fnmatchcase(rel, g) for g in globs)


def protected_path(path: str, places: Places) -> bool:
    """True when an agent may not write ``path`` (absolute, normalized)."""
    if is_kill_file(path, places):
        return False
    if _under(path, places.krewkal_home):
        return True
    if "/.krewkal/" in path + "/":
        return True
    roots = [places.user_home]
    if places.workspace:
        roots.append(places.workspace)
    # Project-level settings in any directory between the workspace and the file.
    parent = posixpath.dirname(path)
    while parent and parent != "/":
        roots.append(parent)
        parent = posixpath.dirname(parent)
    if any(_rel_matches(path, root, _SETTINGS_GLOBS) for root in roots):
        return True
    return path.endswith("/managed-settings.json") or path.endswith("/cursor/hooks.json")


def inbox_path(path: str, places: Places) -> bool:
    """True for Claude Code team inbox files."""
    return _rel_matches(path, places.user_home, (_INBOX_GLOB,))


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def write_targets(tool_input: Mapping[str, Any], cwd: str, user_home: str) -> list[str]:
    """Absolute paths a file tool call writes."""
    out = []
    for key in PATH_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            out.append(_norm(_expand_home(value, user_home), cwd))
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        for edit in edits:
            if isinstance(edit, Mapping):
                out.extend(write_targets(edit, cwd, user_home))
    return out


def admin_command(command: str) -> str | None:
    """The krewkal admin subcommand a shell command runs, if any."""
    for found in _KREWKAL_WORD.finditer(command):
        rest = command[found.end() :]
        end = _SEGMENT_END.search(rest)
        segment = rest[: end.start()] if end else rest
        try:
            tokens = shlex.split(segment, posix=True)
        except ValueError:
            tokens = segment.split()
        words: list[str] = []
        skip = False
        for token in tokens:
            if skip:
                skip = False
                continue
            if token in _VALUE_OPTIONS:
                skip = True
                continue
            if token.startswith("-") and token != "--fix" and not token.startswith("--scrub"):  # noqa: S105
                continue
            words.append(token)
        name = _admin_name(words)
        if name:
            return name
    return None


def _admin_name(words: list[str]) -> str | None:  # noqa: PLR0911
    if not words:
        return None
    first, rest = words[0], words[1:]
    if first in _ADMIN_FIRST:
        return first
    if first == "run" and rest[:1] in (["start"], ["resume"], ["end"]):
        return f"run {rest[0]}"
    if first == "policy" and rest[:1] == ["apply"]:
        return "policy apply"
    if first == "trial" and rest[:1] in (["start"], ["enforce"]):
        return f"trial {rest[0]}"
    if first == "doctor" and "--fix" in rest:
        return "doctor --fix"
    if first == "recorder" and (rest[:1] == ["rotate-key"] or rest[:2] == ["anchor", "set"]):
        return "recorder " + " ".join(rest[:2] if rest[:1] == ["anchor"] else rest[:1])
    if first == "export" and ("--scrub=none" in rest or "none" in rest):
        return "export --scrub none"
    return None


def shell_violation(command: str) -> str | None:
    """Why a shell command breaks self-protection, or ``None``."""
    if _DISABLE_HOOKS.search(command):
        return "sets disableAllHooks"
    name = admin_command(command)
    if name:
        return f"runs the admin command 'krewkal {name}'"
    if _SHELL_STOPS.search(command) and (
        "krewkald" in command or _SETTINGS_FRAGMENT.search(command)
    ):
        return "stops the daemon or edits tool settings in one call"
    without_kill = _SHELL_KILL_FILE.sub(" ", command)
    if _SHELL_PROTECTED.search(without_kill) and _SHELL_WRITES.search(without_kill):
        return "writes to a protected KrewKal or tool settings path"
    return None


def check(  # noqa: PLR0911
    tool_name: str, tool_input: Mapping[str, Any], cwd: str, places: Places
) -> tuple[str, str] | None:
    """``(rule_id, detail)`` when a built-in protection rule matches, else ``None``."""
    if tool_name == "shell":
        command = tool_input.get("command")
        if isinstance(command, str):
            detail = shell_violation(command)
            if detail:
                return SELF_PROTECTION, detail
        return None
    if tool_name in WRITE_TOOLS:
        for target in write_targets(tool_input, cwd, places.user_home):
            if protected_path(target, places):
                return SELF_PROTECTION, "writes to a protected path"
            if inbox_path(target, places):
                return TEAM_INBOX, "writes to a team inbox"
        if any(_DISABLE_HOOKS.search(s) for s in _strings(dict(tool_input))):
            return SELF_PROTECTION, "sets disableAllHooks"
    if tool_name in ("mcp", "other") and any(
        _DISABLE_HOOKS.search(s) for s in _strings(dict(tool_input))
    ):
        return SELF_PROTECTION, "sets disableAllHooks"
    return None


def default_places(krewkal_home: str, workspace: str | None) -> Places:
    """Places for the current user."""
    return Places(
        krewkal_home=posixpath.normpath(krewkal_home),
        user_home=posixpath.normpath(os.path.expanduser("~")),
        workspace=workspace,
    )
