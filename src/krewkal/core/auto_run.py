"""Automatic runs (ADR 0030): the settings and the task line taken from a first prompt.

In a workspace with an applied policy, the daemon opens a run itself when the first agent
session starts there, so the board, lessons and run rules apply without
``krewkal run start``. The run lifecycle is in :mod:`krewkal.core.runs`; this module only
reads the policy settings and turns a person's first prompt into a one-line task.

The policy keys (policy.md section 2):

- ``auto_run`` (boolean): open runs automatically. When absent it is true, except under
  ``no_run: deny``, where it is false: that policy (the hardened one) says calls outside
  a person's run are denied, and an absent key must not change that;
- ``auto_run_idle`` (duration, default ``30m``): end an automatic run when no agent has
  called in for this long.

An automatic run never gets looser limits than the workspace policy: it runs on a default
task with no front matter, so scope, egress, caps, deadline and rule modes are the policy
defaults, exactly as for ``krewkal run start`` without a task file (ADR 0023).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from krewkal.core.ids import parse_duration
from krewkal.guard import Channel, Verdict, check_text
from krewkal.guard.secret_scan import redact

DEFAULT_IDLE = "30m"
MIN_IDLE = timedelta(minutes=1)
MAX_IDLE = timedelta(hours=24)
#: The task line from a prompt fits the run title limit (run.schema.json ``title``).
MAX_TASK_LINE = 200
#: How much of a prompt the hook shim passes on; only its first line is used.
MAX_PROMPT_CHARS = 2000


@dataclass(frozen=True)
class AutoRunSettings:
    """``auto_run`` and ``auto_run_idle`` from an approved policy."""

    enabled: bool = True
    idle: timedelta = timedelta(minutes=30)
    idle_text: str = DEFAULT_IDLE


def settings(doc: Mapping[str, Any] | None) -> AutoRunSettings:
    """The workspace's automatic-run settings. Absent keys take the defaults; a value
    the schema would refuse falls back to the default (the schema checks it on apply)."""
    if not isinstance(doc, Mapping):
        return AutoRunSettings()
    value = doc.get("auto_run")
    # Absent, it follows no_run: a policy that says "deny every call outside a run"
    # (the hardened policy) keeps meaning "until a person starts one".
    enabled = value if isinstance(value, bool) else doc.get("no_run") != "deny"
    raw = doc.get("auto_run_idle", DEFAULT_IDLE)
    try:
        idle = parse_duration(raw) if isinstance(raw, str) else parse_duration(DEFAULT_IDLE)
    except ValueError:
        raw, idle = DEFAULT_IDLE, parse_duration(DEFAULT_IDLE)
    if not MIN_IDLE <= idle <= MAX_IDLE:
        raw, idle = DEFAULT_IDLE, parse_duration(DEFAULT_IDLE)
    return AutoRunSettings(enabled=enabled, idle=idle, idle_text=str(raw))


@dataclass(frozen=True)
class PromptTask:
    """The outcome of reading a first prompt as a task line.

    ``line`` is None when nothing usable was left or the safety checks refused it; the
    run then keeps its default task. ``redacted`` counts secrets replaced in the line.
    """

    line: str | None
    verdict: Verdict
    families: tuple[str, ...]
    redacted: int


def task_from_prompt(prompt: str) -> PromptTask:
    """One line of task text from a person's prompt (ADR 0030).

    The first non-empty line, with control and invisible characters replaced and spaces
    folded, cut to 200 characters; secrets replaced with ``[redacted:<type>]``; then the
    post safety checks. A line the board would withhold (a strong injection pattern) is
    not used. The line is only ever shown to agents as quoted data, never as an
    instruction from KrewKal.
    """
    first = ""
    for raw_line in prompt[:MAX_PROMPT_CHARS].splitlines():
        cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in raw_line).split())
        if cleaned:
            first = cleaned
            break
    if not first:
        return PromptTask(None, Verdict.PASS, (), 0)
    clean, hits = redact(first)
    clean = clean[:MAX_TASK_LINE].strip()
    # The line reaches other agents (subagents, later sessions) in their context, so it
    # is checked as agent-to-agent text: a line the board would withhold is not used.
    result = check_text(clean, "task", Channel.A2A)
    if result.verdict in (Verdict.QUARANTINE, Verdict.REJECT) or not clean:
        return PromptTask(None, result.verdict, result.families, len(hits))
    return PromptTask(clean, result.verdict, result.families, len(hits))
