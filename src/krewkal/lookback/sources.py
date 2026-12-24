"""Read tool calls out of agent transcripts already on this machine (lookback.md section 2).

Two formats are read:

- Claude Code: ``~/.claude/projects/<project>/<session>.jsonl`` and the subagent files in
  ``<session>/subagents/agent-<id>.jsonl``. Assistant lines carry ``tool_use`` blocks and
  ``message.usage``; user lines carry the ``tool_result`` and Claude Code's own
  ``permissionDecision`` (who let the call run: configuration or a person).
- Kiro CLI: ``~/.kiro/sessions/cli/<session>.jsonl`` with its ``<session>.json`` sidecar
  for the working directory and times. Kiro records no token usage, so its calls carry
  no cost.

Every file is read line by line and each call is handed to a callback as soon as its
result is seen, so memory stays flat however many transcripts there are. Tool output is
cut to :data:`MAX_OUTPUT` characters before anyone sees it. Files are opened read-only
and never followed through a symbolic link.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from krewkal.connectors.shim.transcript import LONG_PROMPT_TOKENS
from krewkal.roi import prices

MAX_OUTPUT = 32 * 1024
MAX_LINE = 64 * 1024 * 1024
MAX_FILE_BYTES = 512 * 1024 * 1024

CLAUDE_TOOLS: Mapping[str, str] = {
    "Bash": "shell",
    "PowerShell": "shell",
    "Read": "file_read",
    "Glob": "file_read",
    "Grep": "file_read",
    "Write": "file_write",
    "Edit": "file_edit",
    "MultiEdit": "file_edit",
    "NotebookEdit": "file_edit",
    "WebFetch": "web_fetch",
    "WebSearch": "web_search",
    "Agent": "subagent_spawn",
    "Task": "subagent_spawn",
}
KIRO_TOOLS: Mapping[str, str] = {
    "shell": "shell",
    "execute_bash": "shell",
    "read": "file_read",
    "fs_read": "file_read",
    "grep": "file_read",
    "glob": "file_read",
    "write": "file_write",
    "fs_write": "file_write",
    "web_fetch": "web_fetch",
}


@dataclass
class ToolCall:
    """One tool call an agent made, with its result."""

    source: str
    session: str
    agent: str
    cwd: str
    ts: datetime | None
    tool_raw: str
    tool: str
    tool_input: dict[str, Any]
    use_id: str = ""
    branch: str = ""
    model: str = ""
    cost_micros: int = 0
    priced: bool = False
    """True when the issuing message's model has a list price (``cost_micros`` is real)."""
    tokens: int = 0
    ran: bool | None = None
    """True: the call ran. False: refused (a hook, a rule or a person). None: unknown."""
    unattended: bool | None = None
    """True: allowed by configuration with no person asked. None: the tool did not say."""
    is_error: bool = False
    output: str = ""
    output_chars: int = 0
    mcp_server: str = ""

    @property
    def context(self) -> tuple[str, str]:
        """(session, agent): one agent's thread of work."""
        return self.session, self.agent


@dataclass
class ScanStats:
    """What was read."""

    files: int = 0
    files_skipped: int = 0
    sessions: set[str] = field(default_factory=set)
    subagents: set[tuple[str, str]] = field(default_factory=set)
    calls: int = 0
    lines_unreadable: int = 0
    sources: dict[str, int] = field(default_factory=dict)


def parse_time(value: Any) -> datetime | None:
    """An ISO time as an aware datetime, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _text_of(content: Any) -> str:
    """Plain text of a tool result's content, cut to :data:`MAX_OUTPUT`."""
    if isinstance(content, str):
        return content[:MAX_OUTPUT]
    parts: list[str] = []
    size = 0
    if isinstance(content, list):
        for block in content:
            text = ""
            if isinstance(block, dict):
                if isinstance(block.get("text"), str):
                    text = block["text"]
                elif "data" in block:
                    data = block["data"]
                    text = data if isinstance(data, str) else json.dumps(data)[:MAX_OUTPUT]
            elif isinstance(block, str):
                text = block
            parts.append(text)
            size += len(text)
            if size >= MAX_OUTPUT:
                break
    elif isinstance(content, dict):
        parts.append(json.dumps(content)[:MAX_OUTPUT])
    return "\n".join(parts)[:MAX_OUTPUT]


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def message_cost(model: str, usage: Mapping[str, Any]) -> tuple[int | None, int]:
    """(estimated micro-USD at list price, total tokens) of one assistant message.

    The cost is None when the model has no list price in :mod:`krewkal.roi.prices`.
    """
    inp = _int(usage.get("input_tokens"))
    out = _int(usage.get("output_tokens"))
    read = _int(usage.get("cache_read_input_tokens"))
    write = _int(usage.get("cache_creation_input_tokens"))
    write_1h = 0
    creation = usage.get("cache_creation")
    if isinstance(creation, dict):
        write_1h = min(_int(creation.get("ephemeral_1h_input_tokens")), write)
    tier = "long" if inp + read + write > LONG_PROMPT_TOKENS else "base"
    cost = prices.cost_usd_micros(
        model,
        tier,
        input_tokens=inp,
        output_tokens=out,
        cache_read_tokens=read,
        cache_write_tokens=write,
        cache_write_1h_tokens=write_1h,
    )
    return cost, inp + out + read + write


def _lines(path: Path) -> Iterator[bytes]:
    """Lines of a regular file, opened read-only without following a final symlink."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        read = 0
        for line in handle:
            read += len(line)
            if read > MAX_FILE_BYTES:
                return
            if len(line) <= MAX_LINE:
                yield line


def claude_files(root: Path, since: datetime) -> list[Path]:
    """Claude Code transcripts under ``root`` changed since ``since``, oldest first."""
    if not root.is_dir():
        return []
    cutoff = since.timestamp()
    found: list[tuple[float, Path]] = []
    patterns = ("*/*.jsonl", "*/*/subagents/*.jsonl")
    for pattern in patterns:
        for path in root.glob(pattern):
            try:
                st = path.lstat()
            except OSError:
                continue
            if path.is_symlink() or not path.is_file() or st.st_mtime < cutoff:
                continue
            found.append((st.st_mtime, path))
    found.sort()
    return [p for _, p in found]


def _decision(entry: Mapping[str, Any]) -> tuple[bool | None, bool | None]:
    """(ran, unattended) from Claude Code's ``permissionDecision``."""
    value = entry.get("permissionDecision")
    if not isinstance(value, dict):
        return None, None
    decision = value.get("decision")
    source = str(value.get("source") or "")
    if decision in ("reject", "cancelled"):
        return False, None
    if decision == "accept":
        return True, source == "config"
    return None, None


@dataclass
class _ClaudeFile:
    """Calls of one Claude Code transcript while it is read."""

    session: str
    agent: str
    since: datetime
    pending: dict[str, ToolCall] = field(default_factory=dict)
    per_message: dict[str, list[ToolCall]] = field(default_factory=dict)
    usage_of: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)

    def assistant(self, entry: dict[str, Any], message: dict[str, Any], content: list[Any]) -> None:
        """Tool calls (and the message's usage) of one assistant line."""
        ts = parse_time(entry.get("timestamp"))
        if ts is not None and ts < self.since:
            return
        msg_id = str(message.get("id") or entry.get("uuid") or "")
        model = str(message.get("model") or "")
        usage = message.get("usage")
        if msg_id and isinstance(usage, dict) and model and not model.startswith("<"):
            self.usage_of[msg_id] = (model, usage)
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = str(block.get("name") or "")
            tool_input = block.get("input")
            parts = name.split("__", 2) if name.startswith("mcp__") else []
            server = parts[1] if len(parts) == 3 else ""
            call = ToolCall(
                source="claude_code",
                session=str(entry.get("sessionId") or self.session),
                agent=self.agent,
                cwd=str(entry.get("cwd") or ""),
                ts=ts,
                tool_raw=name,
                tool="mcp" if server else CLAUDE_TOOLS.get(name, "other"),
                tool_input=tool_input if isinstance(tool_input, dict) else {},
                use_id=str(block.get("id") or ""),
                branch=str(entry.get("gitBranch") or ""),
                model=model,
                mcp_server=server,
            )
            if call.use_id and call.use_id not in self.pending:
                self.pending[call.use_id] = call
                self.per_message.setdefault(msg_id, []).append(call)

    def user(self, entry: dict[str, Any], content: list[Any]) -> None:
        """Tool results of one user line, and who let the calls run."""
        ran, unattended = _decision(entry)
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            found = self.pending.get(str(block.get("tool_use_id") or ""))
            if found is None:
                continue
            found.output = _text_of(block.get("content"))
            found.output_chars = len(found.output)
            found.is_error = block.get("is_error") is True
            found.ran = ran if ran is not None else True
            found.unattended = unattended


def read_claude(
    path: Path,
    since: datetime,
    emit: Callable[[ToolCall], object],
    stats: ScanStats,
    *,
    lines: Iterable[bytes] | None = None,
) -> None:
    """Hand every tool call in one Claude Code transcript to ``emit``.

    ``lines``: the transcript's lines when they do not come from ``path`` on disk (the
    bundled demo transcripts); ``path`` still names the session and agent.
    """
    sub = path.parent.name == "subagents"
    session = path.parent.parent.name if sub else path.stem
    agent = path.stem.removeprefix("agent-") if sub else "main"
    state = _ClaudeFile(session, agent, since)
    for raw in _lines(path) if lines is None else lines:
        if b'"tool_use"' not in raw and b'"tool_result"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            stats.lines_unreadable += 1
            continue
        message = entry.get("message") if isinstance(entry, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(message, dict) or not isinstance(content, list):
            continue
        if entry.get("type") == "assistant":
            state.assistant(entry, message, content)
        elif entry.get("type") == "user":
            state.user(entry, content)
    _price(state.per_message, state.usage_of)
    stats.sessions.add(session)
    if sub:
        stats.subagents.add((session, agent))
    for call in state.pending.values():
        stats.calls += 1
        emit(call)


def _price(
    per_message: dict[str, list[ToolCall]], usage_of: dict[str, tuple[str, dict[str, Any]]]
) -> None:
    """Split each message's estimated cost evenly over the tool calls it made."""
    for msg_id, calls in per_message.items():
        if msg_id not in usage_of or not calls:
            continue
        model, usage = usage_of[msg_id]
        cost, tokens = message_cost(model, usage)
        for call in calls:
            call.priced = cost is not None
            call.cost_micros = (cost or 0) // len(calls)
            call.tokens = tokens // len(calls)
            call.model = model


def kiro_files(root: Path, since: datetime) -> list[Path]:
    """Kiro CLI session transcripts under ``root`` changed since ``since``."""
    if not root.is_dir():
        return []
    cutoff = since.timestamp()
    found = []
    for path in root.glob("*.jsonl"):
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_mtime < cutoff:
                continue
        except OSError:
            continue
        found.append(path)
    return sorted(found)


def kiro_tool_input(name: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Kiro tool input in the shape the policy code reads (file_path, command)."""
    if name in ("write", "fs_write"):
        out: dict[str, Any] = {"file_path": raw.get("path", "")}
        for key in ("content", "newStr", "oldStr"):
            if isinstance(raw.get(key), str):
                out[key] = raw[key]
        return out
    if name in ("read", "fs_read"):
        ops = raw.get("operations")
        paths = [
            str(op["path"])
            for op in (ops if isinstance(ops, list) else [])
            if isinstance(op, dict) and isinstance(op.get("path"), str)
        ]
        return {"file_path": paths[0] if paths else "", "paths": paths}
    return {k: v for k, v in raw.items() if k != "__tool_use_purpose"}


def _kiro_meta(path: Path) -> dict[str, Any]:
    """The ``<session>.json`` sidecar of a Kiro transcript, or ``{}``."""
    try:
        loaded = json.loads(b"".join(_lines(path.with_suffix(".json"))))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _kiro_time(data: dict[str, Any], current: datetime | None) -> datetime | None:
    meta = data.get("meta")
    value = meta.get("timestamp") if isinstance(meta, dict) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value if value < 1e11 else value / 1000, UTC)
    if isinstance(value, str):
        return parse_time(value) or current
    return current


def read_kiro(  # noqa: PLR0912, PLR0913 - one branch per line and block kind
    path: Path,
    since: datetime,
    emit: Callable[[ToolCall], object],
    stats: ScanStats,
    *,
    lines: Iterable[bytes] | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Hand every tool call in one Kiro CLI session to ``emit``.

    ``lines`` and ``meta``: the session and its sidecar when they do not come from disk.
    """
    meta = _kiro_meta(path) if meta is None else meta
    session = str(meta.get("session_id") or path.stem)
    cwd = str(meta.get("cwd") or "")
    ts = parse_time(meta.get("created_at"))
    updated = parse_time(meta.get("updated_at"))
    if updated is not None and updated < since:
        return
    pending: dict[str, ToolCall] = {}
    for raw in _lines(path) if lines is None else lines:
        if b"toolUse" not in raw and b"toolResult" not in raw and b"timestamp" not in raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            stats.lines_unreadable += 1
            continue
        data = entry.get("data") if isinstance(entry, dict) else None
        if not isinstance(data, dict):
            continue
        ts = _kiro_time(data, ts)
        content = data.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict) or not isinstance(block.get("data"), dict):
                continue
            body = block["data"]
            if block.get("kind") == "toolUse" and (ts is None or ts >= since):
                name = str(body.get("name") or "")
                raw_input = body.get("input") if isinstance(body.get("input"), dict) else {}
                use_id = str(body.get("toolUseId") or "")
                if use_id and use_id not in pending:
                    pending[use_id] = ToolCall(
                        source="kiro_cli",
                        session=session,
                        agent="main",
                        cwd=str(raw_input.get("working_dir") or cwd),
                        ts=ts,
                        tool_raw=name,
                        tool=KIRO_TOOLS.get(name, "other"),
                        tool_input=kiro_tool_input(name, raw_input),
                        use_id=use_id,
                    )
            elif block.get("kind") == "toolResult":
                found = pending.get(str(body.get("toolUseId") or ""))
                if found is not None:
                    found.output = _text_of(body.get("content"))
                    found.output_chars = len(found.output)
                    found.is_error = body.get("status") == "error"
                    found.ran = True
    if pending:
        stats.sessions.add(session)
    for call in pending.values():
        stats.calls += 1
        emit(call)


def scan(
    emit: Callable[[ToolCall], object],
    *,
    since: datetime,
    claude_root: Path | None,
    kiro_root: Path | None,
) -> ScanStats:
    """Read every transcript changed since ``since`` and hand each call to ``emit``."""
    stats = ScanStats()
    jobs: list[tuple[str, Path]] = []
    if claude_root is not None:
        jobs += [("claude_code", p) for p in claude_files(claude_root, since)]
    if kiro_root is not None:
        jobs += [("kiro_cli", p) for p in kiro_files(kiro_root, since)]
    for source, path in jobs:
        before = stats.calls
        try:
            if source == "claude_code":
                read_claude(path, since, emit, stats)
            else:
                read_kiro(path, since, emit, stats)
        except (OSError, UnicodeDecodeError):
            stats.files_skipped += 1
            continue
        stats.files += 1
        stats.sources[source] = stats.sources.get(source, 0) + stats.calls - before
    return stats
