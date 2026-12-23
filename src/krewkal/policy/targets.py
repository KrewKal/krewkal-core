"""Paths and hosts a normalized tool event touches, for ``path`` and ``egress`` rules.

Paths come from file tools (``file_path``, ``path`` and the other keys in
:data:`krewkal.policy.self_protection.PATH_KEYS`, ``apply_patch`` headers) and from shell
commands parsed by :mod:`krewkal.policy.shell`. Hosts come from web-fetch tools, MCP calls
with a URL and recognised shell commands.

Every path is made absolute against the event's ``cwd`` and normalized. ``~`` and
``$HOME`` are expanded to the user's home; a path that still holds a ``$`` variable cannot
be resolved and is skipped. Symbolic links are not followed: the engine does no file
system reads, so a link inside the workspace that points outside it is not seen.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any

from krewkal.policy import shell
from krewkal.policy.self_protection import PATH_KEYS
from krewkal.policy.shell import HostUse, Op

READ_TOOLS = frozenset({"file_read"})
WRITE_TOOLS = frozenset({"file_write", "file_edit"})
DELETE_TOOLS = frozenset({"file_delete"})
URL_KEYS = ("url", "uri", "endpoint", "href")
_PATCH_HEADER = re.compile(
    r"^\*\*\* (Add|Update|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.MULTILINE
)
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", "[::1]"})  # noqa: S104
#: Writes here are not "outside scope" for the built-ins: tools use them for scratch files.
TEMP_ROOTS = ("/tmp/", "/private/tmp/", "/var/tmp/", "/var/folders/", "/private/var/folders/")  # noqa: S108


@dataclass(frozen=True)
class Touch:
    """An absolute, normalized path and the operation on it."""

    path: str
    op: Op
    recursive: bool = False
    source: str = "tool"


def expand(path: str, cwd: str, user_home: str) -> str | None:
    """Absolute normalized form of ``path``; ``None`` if a variable is left in it."""
    for prefix in ("$HOME", "${HOME}"):
        if path == prefix or path.startswith(prefix + "/"):
            path = user_home + path[len(prefix) :]
    if path == "~" or path.startswith("~/"):
        path = user_home + path[1:]
    if "$" in path or path.startswith("~"):
        return None
    joined = path if path.startswith("/") else posixpath.join(cwd, path)
    return posixpath.normpath(joined)


def under(path: str, root: str) -> bool:
    """``path`` is ``root`` or inside it."""
    root = root.rstrip("/") or "/"
    return path == root or path.startswith(root + "/") or root == "/"


def in_temp(path: str) -> bool:
    """Inside a system temporary directory (not the directory itself)."""
    return any(path.startswith(r) and len(path) > len(r) for r in TEMP_ROOTS)


@cache
def _glob_regex(glob: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(glob):
        ch = glob[i]
        if glob.startswith("**/", i):
            out.append("(?:[^/]*/)*")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            end = glob.find("]", i + 2)
            if end == -1:
                out.append(re.escape(ch))
                i += 1
            else:
                body = glob[i + 1 : end].replace("\\", "\\\\")
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = end + 1
        else:
            out.append(re.escape(ch))
            i += 1
    return re.compile("".join(out))


def glob_match(glob: str, path: str) -> bool:
    """Shell-style glob match where ``*`` stays in one path segment and ``**`` crosses."""
    return _glob_regex(glob).fullmatch(path) is not None


def anchor_glob(glob: str, workspace: str, user_home: str) -> str:
    """Absolute form of a policy glob: workspace-relative, absolute, or ``~/``."""
    if glob == "~" or glob.startswith("~/"):
        return user_home.rstrip("/") + glob[1:]
    if glob.startswith("/"):
        return glob
    return workspace.rstrip("/") + "/" + glob.lstrip("./")


def _literal_prefix(glob: str) -> str:
    cut = min((glob.find(c) for c in "*?[" if c in glob), default=len(glob))
    return glob[:cut]


def touches(glob_abs: str, touch: Touch) -> bool:
    """``touch`` hits the absolute glob. A recursive operation on a directory hits every
    glob whose fixed part lies inside that directory."""
    if glob_match(glob_abs, touch.path):
        return True
    if touch.recursive:
        prefix = _literal_prefix(glob_abs)
        return under(prefix.rstrip("/") or "/", touch.path)
    return False


def _tool_paths(tool_input: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for key in (*PATH_KEYS, "paths", "files"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            found.append(value)
        elif isinstance(value, list):
            found += [v for v in value if isinstance(v, str) and v]
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        for edit in edits:
            if isinstance(edit, Mapping):
                found += _tool_paths(edit)
    return found


def _patch_paths(text: str) -> list[tuple[str, Op]]:
    out: list[tuple[str, Op]] = []
    for m in _PATCH_HEADER.finditer(text):
        if m.group(3):
            out.append((m.group(3), "write"))
        elif m.group(1) == "Delete":
            out.append((m.group(2), "delete"))
        else:
            out.append((m.group(2), "write"))
    return out


def event_touches(event: Mapping[str, Any], user_home: str) -> list[Touch]:  # noqa: PLR0912
    """Every path a tool event reads, writes or deletes, made absolute."""
    tool_name = event.get("tool_name")
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, Mapping):
        return []
    cwd = str(event.get("cwd") or "/")
    raw: list[tuple[str, Op, bool, str]] = []
    if tool_name == "shell":
        command = tool_input.get("command")
        if isinstance(command, str):
            if "*** Begin Patch" in command:
                raw += [(p, op, False, "patch") for p, op in _patch_paths(command)]
            for cmd in shell.parse(command):
                raw += [(u.path, u.op, u.recursive, "shell") for u in shell.path_uses(cmd)]
    else:
        op: Op | None = None
        if tool_name in READ_TOOLS:
            op = "read"
        elif tool_name in WRITE_TOOLS:
            op = "write"
        elif tool_name in DELETE_TOOLS:
            op = "delete"
        if op is not None:
            raw += [(p, op, False, "tool") for p in _tool_paths(tool_input)]
            patch = tool_input.get("command") or tool_input.get("patch") or tool_input.get("input")
            if isinstance(patch, str) and "*** Begin Patch" in patch:
                raw += [(p, o, False, "patch") for p, o in _patch_paths(patch)]
    out: list[Touch] = []
    for path, op_, recursive, source in raw:
        absolute = expand(path, cwd, user_home)
        if absolute is not None:
            out.append(Touch(absolute, op_, recursive, source))
    return out


def _urls(value: Any, depth: int = 0) -> Iterable[str]:
    if depth > 2 or not isinstance(value, Mapping):
        return
    for key in URL_KEYS:
        item = value.get(key)
        if isinstance(item, str) and "://" in item:
            yield item
    for item in value.values():
        if isinstance(item, Mapping):
            yield from _urls(item, depth + 1)


def event_hosts(event: Mapping[str, Any]) -> list[HostUse]:
    """Every host a tool event reaches, from tools and recognised commands."""
    tool_name = event.get("tool_name")
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, Mapping):
        return []
    hosts: list[HostUse] = []
    if tool_name == "shell":
        command = tool_input.get("command")
        if isinstance(command, str):
            expanded = shell.expand_assignments(command)
            forms = [command] if expanded == command else [command, expanded]
            for form in forms:
                for cmd in shell.parse(form):
                    hosts += shell.host_uses(cmd)
    elif tool_name in ("web_fetch", "mcp", "other"):
        for url in _urls(tool_input):
            found = shell.url_host(url, str(tool_name))
            if found is not None:
                hosts.append(found)
    return [h for h in hosts if h.host not in LOCAL_HOSTS]


def host_matches(host: HostUse, pattern: str) -> bool:
    """``host`` matches a policy host pattern (``name``, ``*.suffix``, optional ``:port``).

    A pattern without a port matches any port. ``*.a.b`` matches ``x.a.b`` but not
    ``a.b``.
    """
    name, sep, port = pattern.lower().rpartition(":")
    if not (sep and port.isdigit()):
        name, port = pattern.lower(), ""
    if port and host.port != int(port):
        return False
    if name.startswith("*."):
        return host.host.endswith(name[1:]) and len(host.host) > len(name) - 1
    return host.host == name
