"""Tighten-only merge of built-in limits, the approved policy and task front matter.

Threat model X2: a cloned repository can ship a policy or a task file. Both are inputs an
agent or a repository author controls, so the merge is monotonic:

1. **Built-in ceilings** (policy.md section 2.1, deadline 8h) are the outer bound.
2. The approved **policy** ``limits`` can only lower the ceilings. Policy ``defaults`` are
   clamped to the resulting limits.
3. The task **front matter** may choose any value up to the limits (task-file.md section
   2.1); values above are lowered and the start prompt says so. ``egress`` hosts must be
   covered by the policy's ``egress.permitted`` list or the start fails. ``scope.write``
   must lie inside the policy's default scope; so must ``scope.scratch`` (extra write
   globs for scratch output, default empty). ``freeze`` can only be turned on.
4. Anything the merge cannot prove is narrower is refused (``task_invalid``) or listed in
   ``widenings``, which the human-presence prompt for ``run start`` shows. The prompt's
   request hash covers the task file hash, so the person approves this exact file.

All functions here are pure.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from krewkal.board.run import CAP_NAMES, Caps
from krewkal.core.ids import duration_minutes, format_minutes

#: Built-in cap maxima. Policy ``limits`` can only lower these.
BUILTIN_MAX_CAPS: Mapping[str, int] = {
    "max_agents": 64,
    "max_subagent_spawns": 256,
    "max_posts_total": 100_000,
    "max_posts_per_agent": 10_000,
    "max_tool_calls_total": 1_000_000,
    "max_tool_calls_per_agent": 100_000,
}

#: Built-in cap defaults. Starting values, not measured ones (policy.md section 2.1).
BUILTIN_DEFAULT_CAPS: Mapping[str, int] = {
    "max_agents": 8,
    "max_subagent_spawns": 16,
    "max_posts_total": 2_000,
    "max_posts_per_agent": 300,
    "max_tool_calls_total": 20_000,
    "max_tool_calls_per_agent": 3_000,
}

BUILTIN_DEFAULT_DEADLINE = "2h"
BUILTIN_MAX_DEADLINE = "8h"
DEFAULT_CHANNELS = ("board",)
KNOWN_CHANNELS = frozenset({"board", "claude_send_message"})


class LimitsError(ValueError):
    """The task front matter asks for something the policy does not allow."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class ResolvedLimits:
    """The values a run starts with. ``notes`` lists clamps; ``widenings`` lists choices
    the person must see before approving the start."""

    caps: Caps
    deadline: str
    egress: tuple[str, ...]
    scope_write: tuple[str, ...]
    freeze: bool
    channels: tuple[str, ...]
    scope_scratch: tuple[str, ...] = field(default=())
    notes: tuple[str, ...] = field(default=())
    widenings: tuple[str, ...] = field(default=())


def _split_host(pattern: str) -> tuple[str, str | None]:
    host, sep, port = pattern.rpartition(":")
    if sep and port.isdigit():
        return host, port
    return pattern, None


def host_covered(candidate: str, permitted: str) -> bool:
    """True when every host ``candidate`` matches is also matched by ``permitted``.

    Ports must be equal (both absent, or the same number). ``*.a.b`` covers ``x.a.b`` and
    ``*.x.a.b`` but not ``a.b`` itself.
    """
    c_host, c_port = _split_host(candidate.lower())
    p_host, p_port = _split_host(permitted.lower())
    if c_port != p_port:
        return False
    if c_host == p_host:
        return True
    if p_host.startswith("*."):
        suffix = p_host[1:]
        bare = c_host[2:] if c_host.startswith("*.") else c_host
        return bare.endswith(suffix) and len(bare) > len(suffix)
    return False


def glob_within(candidate: str, allowed: str) -> bool:
    """Conservative check that the glob ``candidate`` matches nothing ``allowed`` does not.

    Proves containment only for equal globs, for ``**``, and for ``dir/**`` against any
    glob that starts with ``dir/``. Anything else is treated as not contained.
    """
    if allowed in {"**", "**/*"} or candidate == allowed:
        return True
    if allowed.endswith("/**"):
        prefix = allowed[: -len("**")]
        return candidate.startswith(prefix)
    return False


def _get(mapping: Mapping[str, Any] | None, *path: str) -> Any:
    current: Any = mapping
    for key in path:
        if not isinstance(current, Mapping) or key not in current:
            return None
        current = current[key]
    return current


def _limit_caps(policy: Mapping[str, Any]) -> dict[str, int]:
    """Built-in ceilings, lowered (never raised) by the policy's ``limits.caps``."""
    out: dict[str, int] = {}
    for name in CAP_NAMES:
        ceiling = BUILTIN_MAX_CAPS[name]
        asked = _get(policy, "limits", "caps", name)
        if isinstance(asked, int) and asked < ceiling:
            ceiling = asked
        out[name] = ceiling
    return out


def _limit_deadline(policy: Mapping[str, Any], notes: list[str]) -> int:
    """The deadline ceiling in minutes: built-in 8h, lowered by ``limits.deadline``."""
    ceiling = duration_minutes(BUILTIN_MAX_DEADLINE)
    asked = _get(policy, "limits", "deadline")
    if isinstance(asked, str):
        policy_limit = duration_minutes(asked)
        if policy_limit > ceiling:
            notes.append(f"policy deadline limit {asked} lowered to {BUILTIN_MAX_DEADLINE}")
        ceiling = min(ceiling, policy_limit)
    return ceiling


def _resolve_caps(
    policy: Mapping[str, Any], task: Mapping[str, Any], notes: list[str]
) -> dict[str, int]:
    """Task value, else policy default, else built-in default; each clamped to the limit."""
    limits = _limit_caps(policy)
    caps: dict[str, int] = {}
    for name in CAP_NAMES:
        task_value = _get(task, "caps", name)
        policy_value = _get(policy, "defaults", "caps", name)
        if isinstance(task_value, int):
            value, source = task_value, "task"
        elif isinstance(policy_value, int):
            value, source = policy_value, "policy default"
        else:
            value, source = BUILTIN_DEFAULT_CAPS[name], "built-in default"
        if value > limits[name]:
            notes.append(f"{source} {name} {value} lowered to limit {limits[name]}")
            value = limits[name]
        caps[name] = value
    return caps


def _resolve_deadline(policy: Mapping[str, Any], task: Mapping[str, Any], notes: list[str]) -> str:
    """Task deadline, else policy default, else 2h; clamped to the deadline limit."""
    limit = _limit_deadline(policy, notes)
    task_deadline = _get(task, "deadline")
    policy_deadline = _get(policy, "defaults", "deadline")
    if isinstance(task_deadline, str):
        chosen, source = task_deadline, "task"
    elif isinstance(policy_deadline, str):
        chosen, source = policy_deadline, "policy default"
    else:
        chosen, source = BUILTIN_DEFAULT_DEADLINE, "built-in default"
    minutes = duration_minutes(chosen)
    if minutes > limit:
        notes.append(f"{source} deadline {chosen} lowered to limit {format_minutes(limit)}")
        minutes = limit
    return format_minutes(minutes)


def _resolve_egress(
    policy: Mapping[str, Any], task: Mapping[str, Any], notes: list[str], problems: list[str]
) -> list[str]:
    """Every task host must be covered by ``egress.permitted``; policy defaults are
    filtered the same way."""
    permitted = [str(h) for h in (_get(policy, "egress", "permitted") or [])]
    task_egress = _get(task, "egress")
    if isinstance(task_egress, list):
        egress = [str(h) for h in task_egress]
        for host in egress:
            if not any(host_covered(host, p) for p in permitted):
                problems.append(f"egress host {host} is not in the policy's egress.permitted list")
        return egress
    egress = []
    for host in [str(h) for h in (_get(policy, "defaults", "egress") or [])]:
        if any(host_covered(host, p) for p in permitted):
            egress.append(host)
        else:
            notes.append(f"policy default egress host {host} dropped: not in egress.permitted")
    return egress


def _resolve_scope(
    policy: Mapping[str, Any], task: Mapping[str, Any], problems: list[str]
) -> list[str]:
    """Task globs must lie inside the policy's default write scope."""
    policy_scope = [str(g) for g in (_get(policy, "defaults", "scope", "write") or ["**"])]
    task_scope = _get(task, "scope", "write")
    if not isinstance(task_scope, list):
        return policy_scope
    scope = [str(g) for g in task_scope]
    for glob in scope:
        if not any(glob_within(glob, allowed) for allowed in policy_scope):
            problems.append(f"scope.write glob {glob} is outside the policy's default scope")
    return scope


def _resolve_scratch(
    policy: Mapping[str, Any], task: Mapping[str, Any], problems: list[str]
) -> list[str]:
    """Scratch globs: the task's, else the policy's ``defaults.scope.scratch``, else none.

    Scratch globs are extra write globs, so a task's must lie inside the policy's default
    write scope or its scratch list, like ``scope.write``. The system temporary directory
    is never added by default.
    """
    policy_scope = [str(g) for g in (_get(policy, "defaults", "scope", "write") or ["**"])]
    policy_scratch = [str(g) for g in (_get(policy, "defaults", "scope", "scratch") or [])]
    task_scratch = _get(task, "scope", "scratch")
    if not isinstance(task_scratch, list):
        return policy_scratch
    scratch = [str(g) for g in task_scratch]
    bound = [*policy_scope, *policy_scratch]
    for glob in scratch:
        if not any(glob_within(glob, allowed) for allowed in bound):
            problems.append(f"scope.scratch glob {glob} is outside the policy's default scope")
    return scratch


def _resolve_channels(
    task: Mapping[str, Any], widenings: list[str], problems: list[str]
) -> list[str]:
    """The board is always on; any other channel is shown to the person at start."""
    channels = list(DEFAULT_CHANNELS)
    task_channels = _get(task, "channels")
    if isinstance(task_channels, list):
        for channel in task_channels:
            name = str(channel)
            if name not in KNOWN_CHANNELS:
                problems.append(f"unknown channel {name}")
            elif name not in channels:
                channels.append(name)
                widenings.append(f"channel {name} enabled by the task file")
    return channels


def resolve_limits(
    policy: Mapping[str, Any], front_matter: Mapping[str, Any] | None
) -> ResolvedLimits:
    """Merge ``policy`` (the approved, parsed policy document) and ``front_matter`` (the
    ``krewkal`` block of the task file, or None).

    Raises :class:`LimitsError` when the task asks for egress, scope or channels the
    policy does not allow.
    """
    task = front_matter or {}
    notes: list[str] = []
    widenings: list[str] = []
    problems: list[str] = []

    caps = _resolve_caps(policy, task, notes)
    deadline = _resolve_deadline(policy, task, notes)
    egress = _resolve_egress(policy, task, notes, problems)
    scope = _resolve_scope(policy, task, problems)
    scratch = _resolve_scratch(policy, task, problems)

    # Freeze can only be turned on.
    policy_freeze = bool(_get(policy, "defaults", "freeze"))
    freeze = policy_freeze or bool(_get(task, "freeze"))
    if _get(task, "freeze") is False and policy_freeze:
        notes.append("task freeze: false ignored; the policy default is freeze: true")

    channels = _resolve_channels(task, widenings, problems)

    if problems:
        raise LimitsError(problems)
    return ResolvedLimits(
        caps=Caps(**caps),
        deadline=deadline,
        egress=tuple(egress),
        scope_write=tuple(scope),
        freeze=freeze,
        channels=tuple(channels),
        scope_scratch=tuple(scratch),
        notes=tuple(notes),
        widenings=tuple(widenings),
    )
