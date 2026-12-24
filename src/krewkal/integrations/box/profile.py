"""Generate a Strands Box profile from a run's policy (docs/contracts/box.md section 2).

The generator is a pure function of :class:`ProfileInputs`: the same inputs give
byte-identical files, and :attr:`GeneratedProfile.sha256` covers all of them. Nothing here
starts Box or touches the disk except :func:`write_profile`.

What the profile does, as observed on Box 0.1.11 (ADR 0018):

- ``$KREWKAL_HOME`` is denied to the agent in ``[agent.filesystem] deny`` (native tools
  included) and forbidden to the box shell for every file action in ``krewkal.dw``, so a
  shell attempt is denied and recorded.
- ``<workspace>/.krewkal`` is denied to the agent the same way. Tool hook settings in the
  workspace and in the home directory are forbidden to box-shell writes. Box's own
  workspace grant still lets the agent's native file tools write the workspace settings
  folders; Box does not record those writes (box.md section 2, "native file tools").
- Egress is one public route per run egress host; everything else hits Box's default deny.
- ``path`` rules become ``forbid`` rules for the box shell, and reads outside the
  workspace also become agent ``deny`` entries.
- The hook shim is a declared tool whose command is the real Python interpreter, ``-I`` and
  a launcher file in the profile folder. It may read and write only the daemon's run
  folder, and the admin socket is denied to it. It takes its payload by argv, because Box
  gives spawned tools no stdin.
- For Claude Code the profile passes KrewKal's hooks with ``agent-args = ["--settings",
  <json>]``, in exec form (``bash -c <command>``) so they run through the box shell. Box's
  own hook import is off: it can only import the person's ``~/.claude/settings.json``, and a
  profile cannot add a second hooks row for the same file. A copied ``settings.json`` row
  is no use either: Box drops the hooks key when it copies (observed on 0.1.11).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from krewkal.core.paths import (
    ADMIN_SOCKET_NAME,
    atomic_write,
    ensure_private_dir,
    socket_dir_for,
)

#: KrewKal tool name -> Box agent pack (Box 0.1.11 names packs without the '@').
TOOL_PACKS: Mapping[str, str] = {
    "claude_code": "box/claude",
    "codex": "box/codex",
    "kiro_cli": "box/kiro",
}
#: Short names used in profile names.
TOOL_SHORT: Mapping[str, str] = {"claude_code": "claude", "codex": "codex", "kiro_cli": "kiro"}
#: Options KrewKal always sets for Claude Code; the person's options cannot change them.
CLAUDE_FIXED_OPTIONS: Mapping[str, str] = {
    "claude.import-hooks": "false",
    "claude.import-mcp": "false",
    "claude.import-env": "false",
    "claude.import-settings": "false",
}
#: Workspace folders that hold tool hook and MCP settings (policy.md 4.6 self-protection).
WORKSPACE_SETTINGS_DIRS = (".claude", ".codex", ".cursor", ".kiro")
#: Home-relative tool settings that box-shell writes may not touch.
HOME_SETTINGS_PATHS = (".claude", ".claude.json", ".codex", ".cursor", ".kiro")
#: Claude Code hook events wired inside the box, with their shim path.
CLAUDE_HOOKS: Sequence[tuple[str, str]] = (
    ("PreToolUse", "policy"),
    ("PostToolUse", "observe"),
    ("SessionStart", "context"),
)
HOOK_TOOL = "krewkal-hook"
LAUNCHER = "krewkal_hook.py"
SETTINGS_FILE = "claude-settings.json"
POLICY_FILE = "krewkal.dw"
PROFILE_FILE = "profile.toml"
MAX_ROUTE_HOSTS = 100
FS_ALL = ("fs:read", "fs:write", "fs:delete", "fs:move", "fs:other")
FS_CHANGE = ("fs:write", "fs:delete", "fs:move")

_SAFE_PATH = re.compile(r"^/[\x20-\x7e]*$")
_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_ROUTE_HOST = re.compile(rf"^{_LABEL}(\.{_LABEL})*(:[0-9]{{1,5}})?$")
_OPTION_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,31}(\.[a-z][a-z0-9_-]{0,31}){0,3}$")
_OPTION_VALUE = re.compile(r"^[A-Za-z0-9_.:/@=+-]{0,128}$")
_AWS_PROFILE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class ProfileError(ValueError):
    """The inputs cannot be expressed as a safe Box profile."""


@dataclass(frozen=True)
class PathRule:
    """One policy ``path`` rule in enforce mode (policy.md 4.2)."""

    rule_id: str
    globs: tuple[str, ...]
    ops: tuple[str, ...]
    description: str = ""


@dataclass(frozen=True)
class ShimLaunch:
    """How the hook shim starts inside the box.

    ``python`` is the real interpreter path (Box resolves links anyway), ``python_root`` the
    installation folder it needs to read, and ``package_root`` the folder that holds the
    ``krewkal`` package (a ``site-packages`` or a source ``src``).
    """

    python: str
    python_root: str
    package_root: str


@dataclass(frozen=True)
class ProfileInputs:
    """Everything the generated profile depends on. Paths must be absolute and real."""

    run_id: str
    tool: str
    workspace_root: str
    user_home: str
    krewkal_home: str
    box_home: str
    shim: ShimLaunch
    scope_write: tuple[str, ...] = ("**",)
    egress: tuple[str, ...] = ()
    path_rules: tuple[PathRule, ...] = ()
    provider_pack: str | None = None
    options: tuple[tuple[str, str], ...] = ()
    aws_profile: str | None = None
    notes: tuple[str, ...] = field(default=())


@dataclass(frozen=True)
class GeneratedProfile:
    """The generated files by absolute path, the profile name and hash, and notes."""

    name: str
    directory: str
    support_directory: str
    files: Mapping[str, bytes]
    sha256: str
    notes: tuple[str, ...]


def profile_name(run_id: str, tool: str) -> str:
    """A short, stable profile name: Box puts a socket under ``runs/<name>-<id>/``."""
    digest = hashlib.sha256(run_id.encode("ascii")).hexdigest()[:8]
    return f"kk-{TOOL_SHORT[tool]}-{digest}"


def _check_path(path: str, what: str) -> str:
    if not _SAFE_PATH.match(path) or '"' in path or "\\" in path or "*" in path:
        raise ProfileError(f"{what} is not a plain absolute ASCII path: {path!r}")
    return os.path.normpath(path)


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def box_path(path: str, user_home: str) -> str:
    """Box wants paths under the operator's home spelled ``~/...`` in policy text."""
    home = os.path.normpath(user_home)
    if _within(path, home) and path != home:
        return "~/" + path[len(home) :].lstrip("/")
    return path


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def _toml_list(values: Iterable[str]) -> str:
    return "[" + ", ".join(_toml_str(v) for v in values) + "]"


def _cedar_str(value: str) -> str:
    if '"' in value or "\\" in value or not value.isascii():
        raise ProfileError(f"cannot quote {value!r} in a Box policy")
    return f'"{value}"'


def _actions(actions: Sequence[str]) -> str:
    if len(actions) == 1:
        return f'action == Box::Action::"{actions[0]}"'
    return "action in [" + ", ".join(f'Box::Action::"{a}"' for a in actions) + "]"


def _under(path: str) -> str:
    """Cedar condition: the path itself or anything below it."""
    p = _cedar_str(path)
    star = _cedar_str(path.rstrip("/") + "/*")
    return f"(context.input.path == {p} || context.input.path like {star})"


def _forbid(rule_id: str, description: str, actions: Sequence[str], condition: str) -> str:
    return (
        f'@id("{rule_id}")\n'
        f"@description({_cedar_str(description)})\n"
        f"forbid (principal, {_actions(actions)}, resource)\n"
        f"when {{ context.input has path && {condition} }};\n"
    )


def _dw_id(rule_id: str) -> str:
    return "krewkal_" + re.sub(r"[^a-z0-9_]", "_", rule_id.lower())


def _glob_pattern(glob: str, workspace: str, user_home: str) -> tuple[str, bool]:
    """A Cedar ``like`` pattern for a policy glob and whether it is inside the workspace.

    ``**``, ``*`` and ``?`` all become ``*``, which also matches ``/``: the pattern can be
    wider than the glob, never narrower, so a forbid derived from it is never weaker.
    """
    if glob.startswith("~/"):
        absolute = os.path.join(os.path.normpath(user_home), glob[2:])
    elif glob.startswith("/"):
        absolute = glob
    else:
        absolute = os.path.join(workspace, glob)
    pattern = re.sub(r"\*+|\?", "*", absolute)
    if '"' in pattern or "\\" in pattern or not pattern.isascii():
        raise ProfileError(f"path glob {glob!r} cannot be written as a Box pattern")
    prefix = pattern.split("*", 1)[0]
    return box_path(pattern, user_home), _within(os.path.normpath(prefix or "/"), workspace)


def _literal_prefix(glob: str, workspace: str, user_home: str) -> str | None:
    """The folder before the first wildcard, for ``deny`` entries (which take no wildcard)."""
    if glob.startswith("~/"):
        absolute = os.path.join(os.path.normpath(user_home), glob[2:])
    elif glob.startswith("/"):
        absolute = glob
    else:
        absolute = os.path.join(workspace, glob)
    head = re.split(r"[*?\[]", absolute, maxsplit=1)[0]
    if head != absolute:
        head = head.rsplit("/", 1)[0] or "/"
    head = os.path.normpath(head)
    if head in ("/", os.path.normpath(user_home)):
        return None  # too broad to deny as a whole; the forbid rule still applies
    return head


def _scope_rule(inputs: ProfileInputs, workspace: str) -> str | None:
    if any(g in ("**", "**/*") for g in inputs.scope_write):
        return None
    allowed = []
    for glob in inputs.scope_write:
        pattern, inside = _glob_pattern(glob, workspace, inputs.user_home)
        if inside:
            allowed.append(f"context.input.path like {_cedar_str(pattern)}")
    ws = box_path(workspace, inputs.user_home)
    keep = " || ".join(allowed) if allowed else "false"
    condition = f"context.input.path like {_cedar_str(ws + '/*')} && !({keep})"
    return _forbid(
        "krewkal_scope",
        "Writes outside this run's scope are blocked by KrewKal.",
        FS_CHANGE,
        condition,
    )


def _policy_text(inputs: ProfileInputs, workspace: str, kh: str) -> tuple[str, list[str]]:
    home = inputs.user_home
    notes: list[str] = []
    parts = [
        f"// Generated by KrewKal for run {inputs.run_id}. KrewKal rewrites this file before\n"
        "// every box run; edits are lost. Source: docs/contracts/box.md section 2.\n",
        _forbid(
            "krewkal_home",
            "KrewKal's own files are off limits to agents.",
            FS_ALL,
            _under(box_path(kh, home)),
        ),
        _forbid(
            "krewkal_workspace_policy",
            "The workspace's KrewKal folder is off limits to agents.",
            FS_CHANGE,
            _under(box_path(os.path.join(workspace, ".krewkal"), home)),
        ),
    ]
    settings = [os.path.join(workspace, d) for d in WORKSPACE_SETTINGS_DIRS]
    settings += [os.path.join(os.path.normpath(home), p) for p in HOME_SETTINGS_PATHS]
    condition = " || ".join(_under(box_path(p, home)) for p in settings)
    parts.append(
        _forbid(
            "krewkal_tool_settings",
            "Tool hook and MCP settings are managed by KrewKal.",
            FS_CHANGE,
            f"({condition})",
        )
    )
    scope = _scope_rule(inputs, workspace)
    if scope is not None:
        parts.append(scope)
        notes.append(
            "scope.write is enforced for the box shell only; Box's workspace grant still lets "
            "the agent's own file tools write anywhere in the workspace"
        )
    for rule in inputs.path_rules:
        actions: list[str] = []
        if "read" in rule.ops:
            actions.append("fs:read")
        if "write" in rule.ops:
            actions += ["fs:write", "fs:move"]
        if "delete" in rule.ops:
            actions.append("fs:delete")
        patterns = [_glob_pattern(g, workspace, home)[0] for g in rule.globs]
        cond = " || ".join(f"context.input.path like {_cedar_str(p)}" for p in patterns)
        text = rule.description or f"Blocked by the KrewKal policy rule {rule.rule_id}."
        parts.append(_forbid(_dw_id(rule.rule_id), _ascii_line(text), actions, f"({cond})"))
    parts.append(
        '@id("krewkal_hook_spawn")\n'
        'permit (principal, action == Box::Action::"shell:spawn", resource)\n'
        f"when {{ context.input.program_path == {_cedar_str(inputs.shim.python)} }};\n"
    )
    return "\n".join(parts), notes


def _ascii_line(text: str) -> str:
    cleaned = "".join(c if 0x20 <= ord(c) < 0x7F and c not in '"\\' else " " for c in text)
    return " ".join(cleaned.split())[:200] or "Blocked by KrewKal."


def _routes(egress: Sequence[str], notes: list[str]) -> list[str]:
    hosts: list[str] = []
    for host in egress:
        if host.startswith("*."):
            notes.append(f"egress {host}: Box routes take no wildcard, so it stays denied")
            continue
        if not _ROUTE_HOST.match(host) or host.split(":")[0] in ("localhost",):
            notes.append(f"egress {host}: not a public host name, left out")
            continue
        if host not in hosts:
            hosts.append(host)
    if len(hosts) > MAX_ROUTE_HOSTS:
        notes.append(f"egress: only the first {MAX_ROUTE_HOSTS} hosts are routed")
        hosts = hosts[:MAX_ROUTE_HOSTS]
    return hosts


def _hook_command(inputs: ProfileInputs, launcher: str, event: str, path: str) -> str:
    """The box-shell command line for one hook: the payload goes to the shim by argv."""
    parts = [
        inputs.shim.python,
        "-I",
        launcher,
        "claude_code",
        event,
        "--home",
        inputs.krewkal_home,
        "--path",
        path,
    ]
    return " ".join(shlex.quote(p) for p in parts) + ' --payload "$(cat)"'


def _claude_settings(inputs: ProfileInputs, launcher: str, *, skip_prompt: bool) -> str:
    """Claude Code hooks in exec form: ``bash -c <command>``.

    Claude Code inside Box cannot exec ``/bin/sh``, so a shell-form hook never runs. In exec
    form Claude starts ``bash`` from its ``PATH``, which inside the box is the box shell; that
    is the form Box's own hook import writes (observed on 0.1.11).
    """
    hooks: dict[str, list[dict[str, object]]] = {}
    for event, path in CLAUDE_HOOKS:
        command = _hook_command(inputs, launcher, event, path)
        entry: dict[str, object] = {
            "hooks": [{"type": "command", "command": "bash", "args": ["-c", command]}]
        }
        if event in ("PreToolUse", "PostToolUse"):
            entry["matcher"] = "*"
        hooks[event] = [entry]
    settings: dict[str, object] = {"hooks": hooks}
    if skip_prompt:
        # Box's own --settings for this flag comes earlier on the command line; ours wins.
        settings["skipDangerousModePermissionPrompt"] = True
    return json.dumps(settings, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _launcher(package_root: str) -> str:
    """The shim launcher. On the policy path it fails closed (exit 2) when KrewKal cannot
    be imported from ``package_root`` and when the shim itself raises: Claude Code reads
    exit 1 as a non-blocking error and runs the tool (observed inside Box when the package
    was not readable). A ``krewkal`` package found anywhere else on ``sys.path`` (another
    install's ``site-packages``) counts as not importable: the profile pins one package
    folder (ADR 0023)."""
    return (
        '"""KrewKal hook shim launcher for Strands Box (generated). Run with python -I."""\n'
        "import os\n"
        "import sys\n\n"
        f"ROOT = {package_root!r}\n"
        'POLICY = "policy" in sys.argv\n\n\n'
        "def blocked():\n"
        '    sys.stderr.write("KrewKal could not check this call, so it is blocked.\\n")\n'
        "    raise SystemExit(2) from None\n\n\n"
        "sys.path.insert(0, ROOT)\n"
        "try:\n"
        "    import krewkal\n\n"
        "    if not os.path.abspath(krewkal.__file__).startswith(os.path.join(ROOT, '')):\n"
        '        raise ImportError("krewkal found outside the pinned package folder")\n'
        "    from krewkal.connectors.shim.main import main\n"
        "except Exception:  # fail closed on the policy path, silent elsewhere\n"
        "    if POLICY:\n"
        "        blocked()\n"
        "    raise SystemExit(0) from None\n"
        "try:\n"
        "    code = main()\n"
        "except Exception:  # a crash must not read as a non-blocking error\n"
        "    if POLICY:\n"
        "        blocked()\n"
        "    raise\n"
        "raise SystemExit(code)\n"
    )


def _options(inputs: ProfileInputs) -> list[tuple[str, str]]:
    merged: dict[str, str] = {}
    for key, value in inputs.options:
        if not _OPTION_KEY.match(key) or not _OPTION_VALUE.match(value):
            raise ProfileError(f"Box option {key!r} has an unsafe name or value")
        merged[key] = value
    if inputs.tool == "claude_code":
        merged.update(CLAUDE_FIXED_OPTIONS)
    return sorted(merged.items())


def generate_profile(inputs: ProfileInputs) -> GeneratedProfile:  # noqa: PLR0912, PLR0915
    """Build the profile's files. Raises :class:`ProfileError` for unsafe inputs.

    Two folders: ``<box home>/profiles/<name>/`` holds ``profile.toml`` and ``krewkal.dw``
    (Box reads policies only from the profile folder), and
    ``$KREWKAL_HOME/box/profiles/<name>/`` holds the shim launcher and the Claude Code
    settings (a copy of what goes on the command line, for the person to read). The agent
    cannot read ``$KREWKAL_HOME``; the shim tool reads its launcher there through its own
    grant.
    """
    if inputs.tool not in TOOL_PACKS:
        raise ProfileError(f"no Box pack for {inputs.tool}")
    workspace = _check_path(inputs.workspace_root, "workspace")
    kh = _check_path(inputs.krewkal_home, "KrewKal home")
    home = _check_path(inputs.user_home, "home")
    box_home = _check_path(inputs.box_home, "Box home")
    if _within(box_home, kh):
        raise ProfileError("the Box home must not be inside the KrewKal home")
    if _within(kh, workspace) or _within(workspace, kh) or _within(box_home, workspace):
        raise ProfileError("the workspace must not contain, or sit inside, KrewKal's folders")
    shim = ShimLaunch(
        python=_check_path(inputs.shim.python, "shim interpreter"),
        python_root=_check_path(inputs.shim.python_root, "interpreter folder"),
        package_root=_check_path(inputs.shim.package_root, "package folder"),
    )
    if inputs.aws_profile is not None and not _AWS_PROFILE.match(inputs.aws_profile):
        raise ProfileError("aws_profile has unsafe characters")
    name = profile_name(inputs.run_id, inputs.tool)
    directory = os.path.join(box_home, "profiles", name)
    support = os.path.join(kh, "box", "profiles", name)
    notes = list(inputs.notes)

    policy_text, policy_notes = _policy_text(inputs, workspace, kh)
    notes += policy_notes

    packs = [TOOL_PACKS[inputs.tool]]
    provider = inputs.provider_pack.removeprefix("@") if inputs.provider_pack else None
    if provider is not None:
        if not re.match(r"^[a-z0-9_-]{1,32}/[a-z0-9_.-]{1,64}$", provider):
            raise ProfileError(f"unsafe provider pack {inputs.provider_pack!r}")
        packs.append(provider)

    deny = [kh, os.path.join(workspace, ".krewkal")]
    for rule in inputs.path_rules:
        if "read" not in rule.ops:
            continue
        for glob in rule.globs:
            prefix = _literal_prefix(glob, workspace, home)
            if prefix is not None and not _within(prefix, workspace) and prefix not in deny:
                deny.append(prefix)

    # The sockets sit in kh/run unless that path is too long for AF_UNIX; then they move
    # to a short directory outside kh, which the agent must not reach either.
    run_dir = socket_dir_for(kh)
    if not _within(run_dir, kh):
        deny.append(run_dir)
    launcher = os.path.join(support, LAUNCHER)
    lines = [
        f"# Generated by KrewKal for run {inputs.run_id} ({inputs.tool}).",
        "# KrewKal rewrites this folder before every box run; edits are lost.",
        f"packs = {_toml_list(packs)}",
        f"policies = {_toml_list([POLICY_FILE])}",
        "",
    ]
    options = _options(inputs)
    if options:
        lines.append("[options]")
        lines += [f"{k} = {_toml_str(v)}" for k, v in options]
        lines.append("")
    lines += [
        "[agent.filesystem]",
        f"deny = {_toml_list(box_path(p, home) for p in deny)}",
        "",
        f"[tool.{HOOK_TOOL}]",
        f"command = {_toml_list([shim.python, '-I', launcher])}",
        "",
        f"[tool.{HOOK_TOOL}.filesystem]",
        "read = "
        + _toml_list(
            [shim.python_root, os.path.join(shim.package_root, "krewkal"), launcher, run_dir]
        ),
        f"list = {_toml_list([shim.package_root])}",
        f"write = {_toml_list([run_dir])}",
        f"deny = {_toml_list([os.path.join(run_dir, ADMIN_SOCKET_NAME)])}",
        "",
    ]
    for index, host in enumerate(_routes(inputs.egress, notes)):
        lines += [f"[egress.krewkal-{index}]", f"destinations = {_toml_list([host])}", ""]
    if inputs.aws_profile is not None and provider == "box/bedrock":
        lines += [
            "[egress.bedrock]",
            f"secret.ref = {_toml_str('aws://' + inputs.aws_profile)}",
            "",
        ]
    files: dict[str, bytes] = {}
    if inputs.tool == "claude_code":
        skip_prompt = dict(options).get("agent.skip-permissions") == "true"
        settings = _claude_settings(inputs, launcher, skip_prompt=skip_prompt)
        lines.insert(4, f"agent-args = {_toml_list(['--settings', settings])}")
        files[os.path.join(support, SETTINGS_FILE)] = (settings + "\n").encode("ascii")
    else:
        notes.append(
            f"{inputs.tool}: KrewKal hooks are not wired inside Box for this tool yet; "
            "the Box policy still applies"
        )
    files[os.path.join(directory, PROFILE_FILE)] = (
        "\n".join(lines).rstrip("\n").encode("ascii") + b"\n"
    )
    files[os.path.join(directory, POLICY_FILE)] = policy_text.encode("ascii")
    files[launcher] = _launcher(shim.package_root).encode("ascii")
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.encode("ascii") + b"\0" + files[path] + b"\0")
    return GeneratedProfile(
        name=name,
        directory=directory,
        support_directory=support,
        files=files,
        sha256="sha256:" + digest.hexdigest(),
        notes=tuple(notes),
    )


def write_profile(profile: GeneratedProfile) -> Path:
    """Write both folders (0700) and their files (0600). Returns the profile folder.

    Files left over from an earlier generation are removed, so each folder holds exactly
    what :func:`generate_profile` returned.
    """
    for folder in (Path(profile.directory), Path(profile.support_directory)):
        for parent in reversed(folder.parents[:3]):
            if not parent.exists():
                ensure_private_dir(parent)
        ensure_private_dir(folder)
        folder.chmod(0o700)
        wanted = {Path(p).name for p in profile.files if Path(p).parent == folder}
        for existing in folder.iterdir():
            if existing.is_file() and existing.name not in wanted:
                existing.unlink()
    for path, data in profile.files.items():
        atomic_write(Path(path), data, mode=0o600)
    return Path(profile.directory)
