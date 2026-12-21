"""Token usage from a Claude Code transcript, as numbers only (docs/contracts/report.md).

Stdlib only: the hook shim imports this on the observe path. It reads the JSON Lines
transcript a Claude Code hook names in ``transcript_path`` (or ``agent_transcript_path``
on ``SubagentStop``), keeps the ``message.usage`` block of each assistant message and
nothing else, and returns totals per model. No text from the transcript leaves this
module: not prompts, not tool input, not output.

Claude Code writes one line per content block, and the lines of one message repeat its
usage, so usage is kept once per ``message.id`` (the last line wins, since it carries the
final output count).

Haiku 5.5 is priced by prompt length per request (over 100,000 prompt tokens costs more),
so each message is put in tier ``long`` when its prompt (input plus cache reads plus cache
writes) is over that length, else ``base``. The daemon decides which models the tier
changes the price for.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

MAX_TRANSCRIPT_BYTES = 256 * 1024 * 1024
MAX_MODELS = 16
LONG_PROMPT_TOKENS = 100_000
_MARKER = b'"usage"'


@dataclass
class ModelUsage:
    """Totals for one (model, tier) in one transcript."""

    model: str
    tier: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_write_1h_tokens: int = 0
    messages: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Plain dict for the ``usage.report`` call."""
        return {
            "model": self.model,
            "tier": self.tier,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "cache_write_1h_tokens": self.cache_write_1h_tokens,
            "messages": self.messages,
        }


@dataclass
class TranscriptUsage:
    """Per-model totals for one transcript file."""

    models: dict[tuple[str, str], ModelUsage] = field(default_factory=dict)
    truncated: bool = False

    def items(self) -> list[dict[str, Any]]:
        """Sorted list of per-model dicts."""
        return [self.models[key].to_dict() for key in sorted(self.models)]


def _int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return min(value, 2**53 - 1)


def _usage_of(  # noqa: PLR0911 - one return per kind of line skipped
    entry: Any, *, skip_sidechain: bool
) -> tuple[str, str, dict[str, Any]] | None:
    """(message id, model, usage) of one assistant line, or None."""
    if not isinstance(entry, dict) or entry.get("type") != "assistant":
        return None
    if skip_sidechain and entry.get("isSidechain") is True:
        return None
    message = entry.get("message")
    if not isinstance(message, dict):
        return None
    usage = message.get("usage")
    model = message.get("model")
    if not isinstance(usage, dict) or not isinstance(model, str) or not model:
        return None
    if model.startswith("<"):  # "<synthetic>" lines are written by Claude Code, not billed
        return None
    msg_id = message.get("id")
    if not isinstance(msg_id, str) or not msg_id:
        msg_id = str(entry.get("uuid") or entry.get("requestId") or "")
    if not msg_id:
        return None
    return msg_id, model[:128], usage


def read_usage(path: str, *, skip_sidechain: bool = False) -> TranscriptUsage:
    """Read ``path`` and total its usage per (model, tier). Raises OSError on read errors.

    ``skip_sidechain`` leaves out subagent lines that older Claude Code versions wrote
    into the main transcript, so a main session is not counted twice when its subagents'
    own transcripts are reported on ``SubagentStop``. Only ``*.jsonl`` regular files are
    read, at most :data:`MAX_TRANSCRIPT_BYTES`; a longer file is read up to that size
    and marked ``truncated``.
    """
    if not path.startswith("/") or not path.endswith(".jsonl"):
        raise OSError("not an absolute .jsonl path")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    result = TranscriptUsage()
    per_message: dict[str, tuple[str, dict[str, Any]]] = {}
    with os.fdopen(fd, "rb") as handle:
        if not os.path.isfile(path):
            raise OSError("not a regular file")
        read = 0
        for line in handle:
            read += len(line)
            if read > MAX_TRANSCRIPT_BYTES:
                result.truncated = True
                break
            if _MARKER not in line:
                continue
            try:
                found = _usage_of(json.loads(line), skip_sidechain=skip_sidechain)
            except ValueError:
                continue
            if found is not None:
                per_message[found[0]] = (found[1], found[2])
    for model, usage in per_message.values():
        _add(result, model, usage)
    return result


def _add(result: TranscriptUsage, model: str, usage: dict[str, Any]) -> None:
    input_tokens = _int(usage.get("input_tokens"))
    cache_read = _int(usage.get("cache_read_input_tokens"))
    cache_write = _int(usage.get("cache_creation_input_tokens"))
    write_1h = 0
    creation = usage.get("cache_creation")
    if isinstance(creation, dict):
        write_1h = min(_int(creation.get("ephemeral_1h_input_tokens")), cache_write)
    prompt = input_tokens + cache_read + cache_write
    tier = "long" if prompt > LONG_PROMPT_TOKENS else "base"
    key = (model, tier)
    if key not in result.models:
        if len(result.models) >= MAX_MODELS:
            result.truncated = True
            return
        result.models[key] = ModelUsage(model=model, tier=tier)
    item = result.models[key]
    item.input_tokens += input_tokens
    item.output_tokens += _int(usage.get("output_tokens"))
    item.cache_read_tokens += cache_read
    item.cache_write_tokens += cache_write
    item.cache_write_1h_tokens += write_1h
    item.messages += 1


def transcript_paths(raw_event: str, payload: dict[str, Any]) -> list[str]:
    """The transcript to read for a Claude Code event, if any.

    ``SubagentStop`` names the subagent's own transcript in ``agent_transcript_path``;
    ``Stop`` and ``SessionEnd`` name the main session's in ``transcript_path``.
    """
    key = "agent_transcript_path" if raw_event == "SubagentStop" else "transcript_path"
    value = payload.get(key)
    if raw_event not in ("Stop", "SubagentStop", "SessionEnd"):
        return []
    return [value] if isinstance(value, str) and value else []
