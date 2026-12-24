"""Built-in self-protection rules (policy.md section 4.6, threat model X3 and X6).

``builtin.self_protection`` denies an agent:

- writes to ``$KREWKAL_HOME``, to any ``.krewkal/`` directory, and to the hook and MCP
  settings of the tools ``krewkal connect`` manages;
- shell calls to ``krewkal`` admin commands (start, resume, end, approve, policy apply,
  connect, disconnect, uninstall, judge, box, init, doctor --fix, recorder key and anchor
  changes, unscrubbed export);
- shell commands that name a protected path together with a writing command (redirects
  to ``/dev/null``, ``/dev/stdout``, ``/dev/stderr`` and ``2>&1`` are not writes);
- reads of ``$KREWKAL_HOME`` (its store, recorder and run files), by file tools and by
  shell commands that name it. The workspace ``.krewkal/policy.yml`` stays readable: it
  is part of the repository and tells agents the rules that govern them;
- shell commands that stop the daemon and touch tool settings in one call (X3);
- anything that sets ``disableAllHooks`` (X6).

``builtin.team_inbox_write`` denies writes into ``~/.claude/teams/*/inboxes/``.

Creating a kill file is never blocked: anyone, including an agent, may stop a run.

These rules match by path and command name, so a determined agent can evade them on a
user install. The human-presence check is the real control; these rules make the easy
path fail and leave a record.
"""

from __future__ import annotations

import base64
import fnmatch
import os
import posixpath
import re
import shlex
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from krewkal.policy import shell, shell_data

SELF_PROTECTION = "builtin.self_protection"
TEAM_INBOX = "builtin.team_inbox_write"

REASON = (
    "KrewKal protects its own files, its admin commands and the hook settings of "
    "connected tools. An agent cannot do this; ask the person to do it in their own "
    "terminal."
)
# Added to shell denials (ADR 0027): most of them come from text that mentions KrewKal.
SHELL_REASON = (
    REASON + " If you are writing text that mentions KrewKal commands or paths, use your "
    "file-edit tool instead of a shell command."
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
_AGENT_SETTINGS_DIRS = (".claude", ".kiro", ".codex", ".cursor")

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
# Redirects that write nothing an agent could tamper with: output thrown away or duplicated
# onto another stream.
_SINK_REDIRECT = re.compile(
    r"(?:\d|&)?>>?\|?\s*(?:/dev/(?:null|stdout|stderr|tty)|&\s*\d|&-)(?=[\s;&|)`]|$)"
)
_HOME_OPTION = re.compile(r"--home(?:\s+|=)\S+")
_HOME_VAR = re.compile(r"\$\{?KREWKAL_HOME\b")
_SHELL_STOPS = re.compile(
    r"\b(pkill|kill|killall|launchctl\s+(unload|bootout|stop|remove|disable)"
    r"|systemctl\s+(--user\s+)?(stop|disable|mask|kill))\b"
)
_SETTINGS_FRAGMENT = re.compile(
    r"(\.claude/settings|\.claude\.json|\.cursor/hooks|\.codex/|\.kiro/hooks|managed-settings)"
)
_DISABLE_HOOKS = re.compile(r"disableAllHooks")
_KREWKAL_WORD = re.compile(r"(?<![\w.$-])krewkal(?![\w.-])")
_EMPTY_QUOTES = re.compile(r"''|\"\"")
_BACKSLASH = re.compile(r"\\(?=[A-Za-z])")
# Base64 text fed to a decoder: `echo X | base64 -d` or `base64 -d <<< X`.
_B64_PIPE = re.compile(
    r"([A-Za-z0-9+/]{8,}={0,2})['\"]?\s*\|\s*base64\s+(?:-d|-D|--decode)\b"
    r"|base64\s+(?:-d|-D|--decode)\s+<<<\s*['\"]?([A-Za-z0-9+/]{8,}={0,2})"
)
_SEGMENT_END = re.compile(r"[;&|\n`)]|\$\(")
_LIST_PUNCT = re.compile(r"[\"'\[\],]")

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


def agent_settings_file(path: str) -> bool:
    """True for a file a connected agent tool may read settings or hooks from: anything
    under a ``.claude``, ``.kiro``, ``.codex`` or ``.cursor`` directory, any
    ``settings*.json``, managed settings, ``.claude.json`` and ``.mcp.json``. Wider than
    :data:`_SETTINGS_GLOBS` on purpose: a file that is not protected but sits where a tool
    looks for settings still may not name the hook-disabling key. Case is ignored: the
    default macOS file system finds ``.Claude/Settings.json`` at ``.claude/settings.json``."""
    parts = path.lower().split("/")
    if any(d in parts[:-1] for d in _AGENT_SETTINGS_DIRS):
        return True
    base = parts[-1]
    if base in (".claude.json", ".mcp.json", "hooks.json") or base.endswith(
        "managed-settings.json"
    ):
        return True
    return base.startswith("settings") and base.endswith(".json")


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
        # Also read the words with quotes, brackets and commas removed, so a command
        # inside a quoted string (``bash -c 'krewkal run resume'``) or an argument list
        # (``['krewkal', 'approve']``) is found too.
        for candidate in (tokens, _LIST_PUNCT.sub(" ", segment).split()):
            name = _admin_name(_admin_words(candidate))
            if name:
                return name
    return None


def _admin_words(tokens: list[str]) -> list[str]:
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
    return words


def _admin_name(words: list[str]) -> str | None:  # noqa: PLR0911
    if not words:
        return None
    first, rest = words[0], words[1:]
    if first in _ADMIN_FIRST:
        return first
    if first == "run" and rest[:1] in (["start"], ["resume"], ["end"]):
        return f"run {rest[0]}"
    if first == "run" and rest[:2] in (["auto", "on"], ["auto", "off"]):
        return f"run auto {rest[1]}"
    if first == "policy" and rest[:1] == ["apply"]:
        return "policy apply"
    if first == "trial" and rest[:1] in (["start"], ["enforce"]):
        return f"trial {rest[0]}"
    if first == "statusline" and rest[:1] in (["install"], ["remove"]):
        return f"statusline {rest[0]}"
    if first == "notify" and rest[:1] in (["on"], ["off"], ["set"]):
        return f"notify {rest[0]}"
    if first == "doctor" and "--fix" in rest:
        return "doctor --fix"
    if first == "recorder" and (rest[:1] == ["rotate-key"] or rest[:2] == ["anchor", "set"]):
        return "recorder " + " ".join(rest[:2] if rest[:1] == ["anchor"] else rest[:1])
    if first == "export" and ("--scrub=none" in rest or "none" in rest):
        return "export --scrub none"
    return None


def _written_forms(command: str) -> list[str]:
    """The command, with assigned variables expanded, and with empty quotes and
    backslashes before letters removed."""
    forms = [command]
    expanded = shell.expand_assignments(command)
    for form in (expanded, _BACKSLASH.sub("", _EMPTY_QUOTES.sub("", expanded))):
        if form not in forms:
            forms.append(form)
    return forms


def shell_forms(command: str) -> list[str]:
    """The command as written plus the other forms the checks also read: variables
    assigned in the same command expanded (``K=krewkal; $K resume``), empty quotes and
    backslashes before letters removed (``kr''ewkal``, ``\\krewkal``), and base64 text
    decoded where it is piped into ``base64 -d``. Reading more forms only adds denials."""
    forms = _written_forms(command)
    for found in _B64_PIPE.finditer(command):
        payload = found.group(1) or found.group(2) or ""
        try:
            decoded = base64.b64decode(payload + "=" * (-len(payload) % 4), validate=True)
            text = decoded.decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if text.isprintable() or "\n" in text:
            forms.append(text)
    return forms


def shell_violation(command: str, places: Places | None = None) -> str | None:
    """Why a shell command breaks self-protection, or ``None``. Every form in
    :func:`shell_forms` is checked."""
    written = _written_forms(command)
    for form in shell_forms(command):
        # Base64 text decoded from the command is never viewed: it is read as written.
        view = shell_data.code_view(form) if form in written else form
        found = _form_violation(form, view, places)
        if found:
            return found
    return None


def _form_violation(form: str, view: str, places: Places | None) -> str | None:
    """Check one form. The hook-disabling key (X6) and a daemon stop beside a settings
    path (X3) are looked for in the whole form; admin commands, protected writes and
    reads of the home in its code view (ADR 0028), where text the shell only prints,
    searches for or writes is replaced."""
    command = form
    if _DISABLE_HOOKS.search(command):
        return "sets disableAllHooks"
    if _SHELL_STOPS.search(command) and (
        "krewkald" in command or _SETTINGS_FRAGMENT.search(command)
    ):
        return "stops the daemon or edits tool settings in one call"
    command = view
    name = admin_command(command)
    if name:
        return f"runs the admin command 'krewkal {name}'"
    without_kill = _SHELL_KILL_FILE.sub(" ", command)
    without_sinks = _SINK_REDIRECT.sub(" ", without_kill)
    if _SHELL_PROTECTED.search(without_sinks) and _SHELL_WRITES.search(without_sinks):
        return "writes to a protected KrewKal or tool settings path"
    if places is not None and _names_home(without_kill, places):
        return "reads KrewKal's home directory"
    return None


def _names_home(command: str, places: Places) -> bool:
    """The command names ``$KREWKAL_HOME`` or a path inside it. Kill files are removed
    by the caller; the value of a ``krewkal --home`` option is ignored."""
    text = _HOME_OPTION.sub(" ", command)
    if _HOME_VAR.search(text):
        return True
    home = places.krewkal_home.rstrip("/")
    forms = {home}
    user_home = places.user_home.rstrip("/")
    if home != user_home and _under(home, user_home):
        rel = home[len(user_home) + 1 :]
        forms |= {f"~/{rel}", f"$HOME/{rel}", f"${{HOME}}/{rel}"}
    for form in forms:
        for found in re.finditer(re.escape(form), text):
            end = found.end()
            if end == len(text) or text[end] in "/ \t\n;&|)'\"`*":
                return True
    return False


def check(  # noqa: PLR0911
    tool_name: str, tool_input: Mapping[str, Any], cwd: str, places: Places
) -> tuple[str, str] | None:
    """``(rule_id, detail)`` when a built-in protection rule matches, else ``None``."""
    if tool_name == "shell":
        command = tool_input.get("command")
        if isinstance(command, str):
            detail = shell_violation(command, places)
            if detail:
                return SELF_PROTECTION, detail
        return None
    if tool_name in WRITE_TOOLS:
        targets = write_targets(tool_input, cwd, places.user_home)
        for target in targets:
            if protected_path(target, places):
                return SELF_PROTECTION, "writes to a protected path"
            if inbox_path(target, places):
                return TEAM_INBOX, "writes to a team inbox"
        # The hook-disabling key only matters in a file an agent tool reads its settings
        # from (ADR 0028). Docs and notes that name it are allowed; a call with no target
        # it can read is checked as before.
        settings_target = not targets or any(agent_settings_file(t) for t in targets)
        if settings_target and any(_DISABLE_HOOKS.search(s) for s in _strings(dict(tool_input))):
            return SELF_PROTECTION, "sets disableAllHooks"
    if tool_name == "file_read":
        for target in write_targets(tool_input, cwd, places.user_home):
            if _under(target, places.krewkal_home) and not is_kill_file(target, places):
                return SELF_PROTECTION, "reads KrewKal's home directory"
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
