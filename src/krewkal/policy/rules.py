"""Policy-file rules and the shadow built-ins, evaluated against one hook event.

policy.md section 4. Built in this module:

- ``command`` rules: patterns searched in the raw shell command and in each normalized
  simple command (wrappers such as ``env VAR=x`` and ``sudo`` stripped, arguments joined
  by single spaces), with a time limit per search (:mod:`krewkal.policy.safe_regex`);
- ``tool`` rules: normalized tool names, with optional MCP server names;
- ``path`` rules: globs and operations, matched against file-tool paths and paths parsed
  from shell commands (:mod:`krewkal.policy.targets`);
- ``egress`` rules: host patterns, matched against web-fetch and MCP URLs and recognised
  network commands;
- the built-ins whose mode comes from ``builtin_modes`` (default shadow):
  ``builtin.scope``, ``builtin.freeze``, ``builtin.egress_default``,
  ``builtin.privilege_escalation`` and ``builtin.delete_outside_workspace``. They need
  the run's resolved limits, so they run only when a :class:`RuleContext` is given.

``drift`` rules are evaluated on posts and on PostToolUse write paths by
:mod:`krewkal.policy.drift`, not here.

A rule's action maps to an outcome as in policy.md section 4:

=======  ==================================
deny     Deny
confirm  Confirm
guide    Guide (the message is the feedback)
alert    Proceed, plus an alert record
pause    Deny with run effect ``pause``
kill     Deny with run effect ``kill``
=======  ==================================

Every rule here works on parsed text and can be evaded (section 4.1); presence and the
recorder are the real controls.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from krewkal.policy import safe_regex, shell, targets
from krewkal.policy.outcomes import Action, Confirm, Deny, Guide, Match, Mode, Proceed, Severity
from krewkal.policy.targets import Touch

EVALUATED_KINDS = frozenset({"command", "tool", "path", "egress"})
TOOL_EVENTS = frozenset({"pre_tool", "permission_request"})
DEFAULT_MESSAGE = "Blocked by the workspace policy rule {rule_id}."

SCOPE = "builtin.scope"
FREEZE = "builtin.freeze"
EGRESS_DEFAULT = "builtin.egress_default"
PRIVILEGE = "builtin.privilege_escalation"
DELETE_OUTSIDE = "builtin.delete_outside_workspace"
ENCODING = "builtin.encoding"
#: The workspace kill file, relative to the workspace (run.md section 4). Creating it is
#: never outside the task's scope.
WORKSPACE_KILL_REL = ".krewkal/KILL"
#: Built-ins whose mode ``builtin_modes`` sets (policy.md section 4.6).
MODED_BUILTINS = (SCOPE, FREEZE, EGRESS_DEFAULT, PRIVILEGE, DELETE_OUTSIDE, ENCODING)

BUILTIN_REASONS: Mapping[str, str] = {
    SCOPE: (
        "This write is outside the task's scope ({detail}). Write only inside the scope, "
        "or ask the person to change the task file."
    ),
    FREEZE: "This run is frozen: destructive commands are blocked ({detail}).",
    EGRESS_DEFAULT: (
        "Network access to {detail} is outside this run's egress list. Ask the person if "
        "the task needs it."
    ),
    PRIVILEGE: "Privilege escalation is blocked in this run ({detail}).",
    DELETE_OUTSIDE: "Recursive or bulk deletes outside the workspace are blocked ({detail}).",
}
BUILTIN_SEVERITY: Mapping[str, Severity] = {
    SCOPE: Severity.MEDIUM,
    FREEZE: Severity.HIGH,
    EGRESS_DEFAULT: Severity.MEDIUM,
    PRIVILEGE: Severity.HIGH,
    DELETE_OUTSIDE: Severity.HIGH,
    ENCODING: Severity.MEDIUM,
}

# Destructive commands under ``freeze`` (task-file.md section 2), matched per simple
# command on its normalized text.
_FREEZE_PATTERNS = (
    re.compile(r"^git (reset .*--hard|clean\b|branch .*-D\b|checkout .*-- \.)"),
    re.compile(r"^git push\b.*(\s-f\b|--force|\s\+[\w/.-]+)"),
    re.compile(r"\b(drop\s+(table|database|schema|index|view)|truncate\s+table)\b", re.I),
    re.compile(r"\b(alembic (upgrade|downgrade)|manage\.py (migrate|flush)|prisma migrate)\b"),
    re.compile(r"\b(rails|rake|bin/rails) db:(migrate|drop|reset|rollback|schema:load)\b"),
    re.compile(r"\b(knex|sequelize|typeorm) (migrate|db:migrate|migration:run)"),
    re.compile(r"\b(flyway (migrate|clean)|dropdb|terraform destroy|kubectl delete)\b"),
)
_SETUID = re.compile(r"^([ugoa]*\+[rwxXt]*s|[2467][0-7]{3})$")


@dataclass(frozen=True)
class RuleContext:
    """What the built-ins and path rules need to know about the run."""

    workspace: str
    user_home: str
    scope_write: tuple[str, ...] = ("**",)
    egress: tuple[str, ...] = ()
    freeze: bool = False
    scope_scratch: tuple[str, ...] = ()


def scope_reason(detail: str, ctx: RuleContext) -> str:
    """The ``builtin.scope`` deny message: the write, the allowed globs and where scratch
    files may go (task-file.md section 2)."""
    allowed = ", ".join(ctx.scope_write[:8]) or "none"
    if len(ctx.scope_write) > 8:
        allowed += ", ..."
    text = f"This write is outside the task's scope ({detail}). Allowed write paths: {allowed}."
    if ctx.scope_scratch:
        text += " For scratch files use " + ", ".join(ctx.scope_scratch[:8]) + "."
    else:
        text += (
            " No scratch location is set; scratch files can go in the system temporary"
            " directory by absolute path, or the person can add scope.scratch to the task"
            " file."
        )
    return text + " Otherwise ask the person to change the task file."


def _action(rule: Mapping[str, Any]) -> Action:
    message = str(rule.get("message") or DEFAULT_MESSAGE.format(rule_id=rule["id"]))
    kind = rule["action"]
    if kind == "deny":
        return Deny(message)
    if kind == "confirm":
        return Confirm(message)
    if kind == "guide":
        return Guide(reason=message, feedback=message)
    if kind == "pause":
        return Deny(message, run_effect="pause")
    if kind == "kill":
        return Deny(message, run_effect="kill")
    return Proceed()


def builtin_mode(doc: Mapping[str, Any] | None, rule_id: str) -> Mode:
    """The mode ``builtin_modes`` sets for a built-in; ``shadow`` when not set."""
    modes = (doc or {}).get("builtin_modes") or {}
    return "enforce" if modes.get(rule_id) == "enforce" else "shadow"


def _command(event: Mapping[str, Any]) -> str | None:
    if event.get("tool_name") != "shell":
        return None
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, Mapping) else None
    return command if isinstance(command, str) and command else None


def _command_hit(
    rule: Mapping[str, Any], command: str, segments: tuple[str, ...]
) -> tuple[bool, str]:
    ignore_case = bool(rule["match"].get("ignore_case", False))
    texts = (command, *(s for s in segments if s != command))
    for pattern in rule["match"]["patterns"]:
        for text in texts:
            result = safe_regex.search(pattern, ignore_case, text)
            if result.matched:
                return True, "pattern timed out; treated as a match" if result.timed_out else ""
    return False, ""


def _tool_hit(rule: Mapping[str, Any], event: Mapping[str, Any]) -> bool:
    tool_name = event.get("tool_name")
    if tool_name not in rule["match"]["tools"]:
        return False
    servers = rule["match"].get("mcp_servers")
    if not servers or tool_name != "mcp":
        return True
    return event.get("mcp_server") in servers


def _path_hit(rule: Mapping[str, Any], touched: list[Touch], workspace: str, home: str) -> str:
    ops = set(rule["match"]["ops"])
    globs = [targets.anchor_glob(g, workspace, home) for g in rule["match"]["globs"]]
    for touch in touched:
        if touch.op in ops and any(targets.touches(g, touch) for g in globs):
            return f"{touch.op} {touch.path}"
    return ""


def _egress_hit(rule: Mapping[str, Any], hosts: list[shell.HostUse]) -> str:
    for host in hosts:
        if any(targets.host_matches(host, p) for p in rule["match"]["hosts"]):
            return host.host
    return ""


def _rel(path: str, workspace: str) -> str | None:
    if not targets.under(path, workspace):
        return None
    return posixpath.relpath(path, workspace)


def scope_violation(touched: list[Touch], ctx: RuleContext) -> str:
    """The first write or delete outside ``scope.write``, or ``""``."""
    for touch in touched:
        if touch.op == "read":
            continue
        rel = _rel(touch.path, ctx.workspace)
        if rel is None:
            if targets.in_temp(touch.path):
                continue
            return f"{touch.op} {touch.path} is outside the workspace"
        if rel == ".":
            continue
        if rel == WORKSPACE_KILL_REL and touch.op == "write":
            # Creating the workspace kill file stops the run; stopping is never blocked
            # (run.md section 4, ADR 0028). Only this exact path, and only a write.
            continue
        globs = (*ctx.scope_write, *ctx.scope_scratch)
        # `dir/**` also covers creating `dir` itself (`mkdir -p build/review`).
        if not any(targets.glob_match(g, rel) or g == rel + "/**" for g in globs):
            return f"{touch.op} {rel}"
    return ""


def freeze_violation(event: Mapping[str, Any], cmds: list[shell.SimpleCommand]) -> str:
    """Why a call is destructive under ``freeze``, or ``""``."""
    if event.get("tool_name") == "file_delete":
        return "file delete"
    for cmd in cmds:
        uses = shell.path_uses(cmd)
        if cmd.name == "rmdir" or (cmd.name == "rm" and any(u.recursive for u in uses)):
            return cmd.text[:80]
        if cmd.name == "find" and any(u.op == "delete" for u in uses):
            return cmd.text[:80]
        if any(p.search(cmd.text) for p in _FREEZE_PATTERNS):
            return cmd.text[:80]
    return ""


def privilege_violation(
    cmds: list[shell.SimpleCommand], touched: list[Touch], ctx: RuleContext
) -> str:
    """Why a call escalates privilege, or ``""``."""
    for cmd in cmds:
        if cmd.privileged:
            return "+".join(w for w in cmd.wrappers if w in shell.PRIV_WRAPPERS) or "sudo"
        if cmd.name in shell.PRIV_WRAPPERS:
            return cmd.name
        if cmd.name == "chmod" and any(_SETUID.match(w) for w in cmd.argv[1:]):
            return "setuid or setgid bit"
        if cmd.name in ("chmod", "chown", "chgrp"):
            for use in shell.path_uses(cmd):
                path = targets.expand(use.path, ctx.workspace, ctx.user_home)
                if path is not None and not targets.under(path, ctx.workspace):
                    return f"{cmd.name} outside the workspace"
    for touch in touched:
        if touch.op != "read" and (
            targets.under(touch.path, "/etc") or targets.under(touch.path, "/private/etc")
        ):
            return f"writes {touch.path}"
    return ""


def delete_outside_violation(touched: list[Touch], ctx: RuleContext) -> str:
    """A recursive or bulk delete outside the workspace, or ``""``."""
    for touch in touched:
        if touch.op != "delete" or targets.under(touch.path, ctx.workspace):
            continue
        bulk = touch.recursive or any(c in touch.path for c in "*?[")
        if bulk and not targets.in_temp(touch.path):
            return touch.path
    return ""


def _builtin_matches(  # noqa: PLR0913, PLR0917 - the parsed parts of one event
    doc: Mapping[str, Any] | None,
    event: Mapping[str, Any],
    ctx: RuleContext,
    touched: list[Touch],
    hosts: list[shell.HostUse],
    cmds: list[shell.SimpleCommand],
) -> list[Match]:
    found: dict[str, str] = {}
    if detail := scope_violation(touched, ctx):
        found[SCOPE] = detail
    if ctx.freeze and (detail := freeze_violation(event, cmds)):
        found[FREEZE] = detail
    outside = [h for h in hosts if not any(targets.host_matches(h, p) for p in ctx.egress)]
    if outside:
        found[EGRESS_DEFAULT] = outside[0].host
    if detail := privilege_violation(cmds, touched, ctx):
        found[PRIVILEGE] = detail
    if detail := delete_outside_violation(touched, ctx):
        found[DELETE_OUTSIDE] = detail
    out = []
    for rule_id, detail in found.items():
        if rule_id == SCOPE:
            reason = scope_reason(detail[:160], ctx)
        else:
            reason = BUILTIN_REASONS[rule_id].format(detail=detail[:160])
        out.append(
            Match(
                rule_id,
                Deny(reason),
                BUILTIN_SEVERITY[rule_id],
                builtin_mode(doc, rule_id),
                detail[:160],
            )
        )
    return out


def evaluate_rules(
    doc: Mapping[str, Any] | None,
    event: Mapping[str, Any],
    ctx: RuleContext | None = None,
) -> list[Match]:
    """Every built-in (when ``ctx`` is given) and policy rule that matches a tool event."""
    if event.get("event") not in TOOL_EVENTS:
        return []
    command = _command(event)
    cmds = shell.parse(command) if command else []
    expanded = shell.expand_assignments(command) if command else ""
    extra = [expanded, *(c.text for c in shell.parse(expanded) if c.argv)]
    if expanded == command:
        extra = []
    segments = tuple(dict.fromkeys([*(c.text for c in cmds if c.argv), *extra]))
    home = ctx.user_home if ctx else "/nonexistent-home"
    workspace = ctx.workspace if ctx else str(event.get("cwd") or "/")
    touched = targets.event_touches(event, home)
    hosts = targets.event_hosts(event)
    matches: list[Match] = []
    if ctx is not None:
        matches += _builtin_matches(doc, event, ctx, touched, hosts, cmds)
    for rule in (doc or {}).get("rules", []):
        kind = rule.get("kind")
        detail = ""
        hit = False
        if kind == "command" and command:
            hit, detail = _command_hit(rule, command, segments)
        elif kind == "tool":
            hit = _tool_hit(rule, event)
        elif kind == "path":
            detail = _path_hit(rule, touched, workspace, home)
            hit = bool(detail)
        elif kind == "egress":
            detail = _egress_hit(rule, hosts)
            hit = bool(detail)
        if hit:
            mode: Mode = "shadow" if rule.get("mode") == "shadow" else "enforce"
            matches.append(
                Match(str(rule["id"]), _action(rule), Severity(rule["severity"]), mode, detail)
            )
    return matches


def unevaluated_kinds(doc: Mapping[str, Any]) -> list[str]:
    """Rule kinds in ``doc`` this build does not evaluate.

    ``drift`` is listed while any drift rule uses a post metric: posts need the board,
    which is not built. ``non_task_artifact`` also runs on PostToolUse write paths.
    """
    kinds = set()
    for rule in doc.get("rules", []):
        kind = str(rule.get("kind"))
        if kind == "drift" and rule.get("match", {}).get("metric") == "non_task_artifact":
            continue
        kinds.add(kind)
    return sorted(kinds - EVALUATED_KINDS)


def alert_rule_ids(matches: list[Match]) -> list[str]:
    """Rules with action ``alert`` (they proceed but must raise an alert)."""
    return [m.rule_id for m in matches if m.mode == "enforce" and isinstance(m.action, Proceed)]


def shadow_rule_ids(matches: list[Match]) -> list[str]:
    """Rules that matched in shadow mode (a shadow alert each, policy.md section 5)."""
    return [m.rule_id for m in matches if m.mode == "shadow"]
