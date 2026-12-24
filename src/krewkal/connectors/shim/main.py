"""The hook shim: ``krewkal hook <tool> <raw-event> --home <abs path> --path <p>``.

Contract: docs/contracts/hook-events.md. Stdlib only, so it starts fast; run it with
``python -I`` so a ``.pth`` file or a planted module cannot change it (threat model X4).

Three separate code paths, chosen by ``--path`` (written by ``krewkal connect``, never
guessed here):

- **policy** fails closed: a missing daemon, a timeout, an error or an invalid answer is
  a deny in the tool's format.
- **context** fails open: on any problem it prints nothing and exits 0. This is the
  memory hook behaviour and stays fail-open on purpose.
- **observe** never blocks. A Claude Code ``PostToolUse`` may also carry new board posts
  as context (ADR 0029); that part fails open like the context path.

A kill file denies every policy event and suppresses context, without asking the daemon.
The shim writes only the tool's answer to stdout, once and fully serialized. Claude Code
treats stdout that is not JSON as plain-text success at exit 0, even with
``onFailure: "block"`` (ADR 0014), so a JSON answer that is not valid JSON, or a write
that fails, turns into stderr plus exit 2 on the policy path. Diagnostics go to
``$KREWKAL_HOME/logs/shim.log`` (0600). Each call is timed against the latency budget
(decision.md section 8); a call over budget is logged.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from typing import IO, Any

from krewkal.connectors.shim import render, transcript
from krewkal.connectors.shim.killfiles import kill_reason
from krewkal.connectors.shim.normalize import PATHS, TOOLS, NormalizeError, normalize
from krewkal.core import rpc
from krewkal.core.paths import DECISION_SOCKET_NAME, socket_dir_for

MAX_STDIN = 1 << 20
CONNECT_TIMEOUT_S = 0.1
POLICY_TIMEOUT_S = 1.5
CONTEXT_TIMEOUT_S = 2.0
OBSERVE_TIMEOUT_S = 0.5
BUDGET_MS = 50.0
OUTCOMES = frozenset({"proceed", "deny", "guide", "confirm", "transform"})
USAGE = (
    "usage: krewkal hook <tool> <raw-event> --home <abs path> --path context|policy|observe "
    "[--payload <json> | --payload-env <NAME>]"
)
#: Observe hooks whose answer can add context mid-run, so pushed board posts ride on them
#: (Claude Code ``PostToolUse`` reads ``hookSpecificOutput.additionalContext``).
PUSH_EVENTS = frozenset({("claude_code", "PostToolUse")})
#: Environment variable names the shim may be told to read its payload from (Box only).
PAYLOAD_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class UsageError(Exception):
    """Bad shim arguments."""


def parse_args(argv: Sequence[str]) -> dict[str, str]:
    """``tool``, ``raw_event``, ``home``, ``path``, and the optional ``tool_version``,
    ``payload`` or ``payload_env``.

    ``--payload`` and ``--payload-env`` exist for Strands Box, which gives spawned tools no
    stdin (box.md section 2). With either, stdin is not read at all.
    """
    positional: list[str] = []
    opts: dict[str, str] = {}
    items = list(argv)
    i = 0
    while i < len(items):
        item = items[i]
        if item in ("--home", "--path", "--tool-version", "--payload", "--payload-env"):
            if i + 1 >= len(items):
                raise UsageError(f"{item} needs a value")
            opts[item[2:].replace("-", "_")] = items[i + 1]
            i += 2
            continue
        if item.startswith("--"):
            raise UsageError(f"unknown option {item}")
        positional.append(item)
        i += 1
    if len(positional) != 2:
        raise UsageError("expected <tool> <raw-event>")
    if positional[0] not in TOOLS:
        raise UsageError(f"unknown tool {positional[0]}")
    if opts.get("path") not in PATHS:
        raise UsageError("--path must be context, policy or observe")
    if "payload" in opts and "payload_env" in opts:
        raise UsageError("give --payload or --payload-env, not both")
    if "payload_env" in opts and not PAYLOAD_ENV_NAME.match(opts["payload_env"]):
        raise UsageError("--payload-env must be an upper-case variable name")
    return {"tool": positional[0], "raw_event": positional[1], **opts}


def resolve_home(arg: str | None, env: Mapping[str, str]) -> str:
    """``--home`` wins and the environment is then not read (section 6)."""
    if arg:
        return os.path.abspath(os.path.expanduser(arg))
    value = env.get("KREWKAL_HOME")
    if value:
        return os.path.abspath(os.path.expanduser(value))
    return os.path.join(env.get("HOME") or os.path.expanduser("~"), ".krewkal")


def log(home: str, line: str) -> None:
    """Append one diagnostic line to ``logs/shim.log``. Never raises."""
    try:
        logs = os.path.join(home, "logs")
        if not os.path.isdir(home):
            return
        os.makedirs(logs, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(logs, "shim.log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with os.fdopen(fd, "a", encoding="ascii", errors="replace") as fh:
            fh.write(f"{stamp} {line}\n")
    except OSError:
        pass


def valid_decision(value: Any) -> bool:
    """Minimal structural check of a ``krewkal.decision/1`` answer."""
    return (
        isinstance(value, dict)
        and value.get("schema") == "krewkal.decision/1"
        and value.get("outcome") in OUTCOMES
        and isinstance(value.get("reason", ""), str)
    )


def socket_path(home: str) -> str:
    """The decision socket (threat model X5): hooks never use the admin socket.

    Under ``home/run`` unless that path is too long for ``AF_UNIX`` (ADR 0006 amendment).
    """
    return os.path.join(socket_dir_for(home), DECISION_SOCKET_NAME)


def run_policy(args: dict[str, str], home: str, raw: bytes | None) -> render.Answer:
    """Policy path: fail closed on every error."""
    tool, raw_event = args["tool"], args["raw_event"]
    if raw is None:
        log(home, f"policy {tool} {raw_event}: stdin over 1 MiB")
        return render.fail_closed(tool)
    try:
        event = normalize(tool, raw_event, "policy", raw, tool_version=args.get("tool_version"))
    except NormalizeError as exc:
        log(home, f"policy {tool} {raw_event}: {exc}")
        return render.fail_closed(tool)
    if kill_reason(home, event["cwd"]) is not None:
        return render.deny_answer(tool, raw_event, render.KILL_REASON)
    try:
        decision = rpc.call(
            socket_path(home),
            "hook.decide",
            {"event": event, "client": {"kind": "shim", "version": "1"}},
            connect_timeout=CONNECT_TIMEOUT_S,
            total_timeout=POLICY_TIMEOUT_S,
        )
    except (rpc.DaemonUnreachableError, rpc.RpcError) as exc:
        log(home, f"policy {tool} {raw_event}: {type(exc).__name__}: {exc}")
        return render.fail_closed(tool)
    if not valid_decision(decision):
        log(home, f"policy {tool} {raw_event}: invalid decision")
        return render.fail_closed(tool)
    return render.policy_answer(tool, raw_event, decision)


def run_context(args: dict[str, str], home: str, raw: bytes | None) -> render.Answer:
    """Context path: fail open on every error, with no output."""
    tool, raw_event = args["tool"], args["raw_event"]
    if raw is None:
        return render.Answer()
    try:
        event = normalize(tool, raw_event, "context", raw, tool_version=args.get("tool_version"))
        if kill_reason(home, event["cwd"]) is not None:
            return render.Answer()
        result = rpc.call(
            socket_path(home),
            "hook.context",
            {"event": event, "client": {"kind": "shim", "version": "1"}},
            connect_timeout=CONNECT_TIMEOUT_S,
            total_timeout=CONTEXT_TIMEOUT_S,
        )
    except (NormalizeError, rpc.DaemonUnreachableError, rpc.RpcError) as exc:
        log(home, f"context {tool} {raw_event}: {type(exc).__name__}: {exc}")
        return render.Answer()
    context = result.get("context") if isinstance(result, dict) else None
    if not isinstance(context, str):
        return render.Answer()
    return render.context_answer(tool, raw_event, context)


def run_observe(args: dict[str, str], home: str, raw: bytes | None) -> render.Answer:
    """Observe path: report the event, never block; print only pushed board posts."""
    tool, raw_event = args["tool"], args["raw_event"]
    if raw is None:
        return render.Answer()
    try:
        event = normalize(tool, raw_event, "observe", raw, tool_version=args.get("tool_version"))
        rpc.call(
            socket_path(home),
            "hook.decide",
            {"event": event, "client": {"kind": "shim", "version": "1"}},
            connect_timeout=CONNECT_TIMEOUT_S,
            total_timeout=OBSERVE_TIMEOUT_S,
        )
    except (NormalizeError, rpc.DaemonUnreachableError, rpc.RpcError) as exc:
        log(home, f"observe {tool} {raw_event}: {type(exc).__name__}: {exc}")
        return render.Answer()
    if tool == "claude_code":
        report_usage(home, raw_event, raw, event)
    if (tool, raw_event) in PUSH_EVENTS:
        return pushed_posts(home, tool, raw_event, event)
    return render.Answer()


def pushed_posts(home: str, tool: str, raw_event: str, event: Mapping[str, Any]) -> render.Answer:
    """New board posts for a mid-run hook that can add context (ADR 0029). Fails open."""
    if kill_reason(home, str(event["cwd"])) is not None:
        return render.Answer()
    try:
        result = rpc.call(
            socket_path(home),
            "hook.context",
            {"event": dict(event), "client": {"kind": "shim", "version": "1"}},
            connect_timeout=CONNECT_TIMEOUT_S,
            total_timeout=OBSERVE_TIMEOUT_S,
        )
    except (rpc.DaemonUnreachableError, rpc.RpcError) as exc:
        log(home, f"push {tool} {raw_event}: {type(exc).__name__}: {exc}")
        return render.Answer()
    context = result.get("context") if isinstance(result, dict) else None
    if not isinstance(context, str):
        return render.Answer()
    return render.context_answer(tool, raw_event, context)


def report_usage(home: str, raw_event: str, raw: bytes, event: Mapping[str, Any]) -> None:
    """Send token counts from the transcript a Claude Code stop event names (report.md).

    Numbers only: the transcript is read here, in the tool's own process, and only usage
    counts per model reach the daemon. The daemon never opens a path a hook names. Never
    raises and never blocks the tool.
    """
    try:
        payload = json.loads(raw.decode("utf-8"))
        paths = transcript.transcript_paths(raw_event, payload) if isinstance(payload, dict) else []
        for path in paths:
            usage = transcript.read_usage(path, skip_sidechain=raw_event != "SubagentStop")
            items = usage.items()
            if not items:
                continue
            rpc.call(
                socket_path(home),
                "usage.report",
                {
                    "client": {"kind": "shim", "version": "1"},
                    "tool": event["tool"],
                    "session_id": event["session_id"],
                    "agent_id": event["agent_id"],
                    "cwd": event["cwd"],
                    "transcript_sha256": "sha256:"
                    + hashlib.sha256(path.encode("utf-8", "replace")).hexdigest(),
                    "truncated": usage.truncated,
                    "models": items,
                },
                connect_timeout=CONNECT_TIMEOUT_S,
                total_timeout=OBSERVE_TIMEOUT_S,
            )
    except (OSError, ValueError, KeyError, rpc.DaemonUnreachableError, rpc.RpcError) as exc:
        log(home, f"usage claude_code {raw_event}: {type(exc).__name__}")


def read_stdin(stream: IO[bytes]) -> bytes | None:
    """At most 1 MiB; ``None`` when there is more."""
    data = stream.read(MAX_STDIN + 1)
    return None if len(data) > MAX_STDIN else data


def read_payload(args: Mapping[str, str], stdin: IO[bytes], env: Mapping[str, str]) -> bytes | None:
    """The raw tool payload: ``--payload``, ``--payload-env`` or stdin, at most 1 MiB.

    ``None`` means too large. A named variable that is unset gives an empty payload,
    which fails to normalize: a deny on the policy path.
    """
    if "payload" in args:
        data = args["payload"].encode("utf-8", "surrogateescape")
    elif "payload_env" in args:
        data = env.get(args["payload_env"], "").encode("utf-8", "surrogateescape")
    else:
        return read_stdin(stdin)
    return None if len(data) > MAX_STDIN else data


def _answer(
    args: dict[str, str],
    home: str,
    path: str,
    stdin: IO[bytes],
    env: Mapping[str, str] | None = None,
) -> render.Answer:
    """Run one path. Any unexpected error is a deny on the policy path and silence elsewhere.

    An uncaught exception would exit 1 with a traceback, which Claude Code and Codex
    treat as a non-blocking error: the tool call would go ahead. So nothing escapes here.
    """
    try:
        raw = read_payload(args, stdin, os.environ if env is None else env)
        if path == "policy":
            return run_policy(args, home, raw)
        if path == "context":
            return run_context(args, home, raw)
        return run_observe(args, home, raw)
    except Exception as exc:  # every failure must map to the path's rule
        log(home, f"{path} {args['tool']} {args['raw_event']}: unexpected {type(exc).__name__}")
        return render.fail_closed(args["tool"]) if path == "policy" else render.Answer()


def run(
    argv: Sequence[str],
    stdin: IO[bytes],
    stdout: IO[str],
    stderr: IO[str],
    env: Mapping[str, str] | None = None,
) -> int:
    """Run one hook call. Returns the exit code."""
    started = time.perf_counter()
    source = os.environ if env is None else env
    try:
        args = parse_args(argv)
    except UsageError as exc:
        stderr.write(f"{USAGE}\n{exc}\n")
        return 2
    home = resolve_home(args.get("home"), source)
    path = args["path"]
    answer = checked_answer(args["tool"], path, _answer(args, home, path, stdin, source))
    code = emit(answer, path, stdout, stderr)
    if code != answer.code:
        log(home, f"{path} {args['tool']} {args['raw_event']}: stdout write failed")
    elapsed_ms = (time.perf_counter() - started) * 1000
    if elapsed_ms > BUDGET_MS:
        log(home, f"budget {path} {args['tool']} {args['raw_event']}: {elapsed_ms:.1f} ms")
    return code


def _json_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


def checked_answer(tool: str, path: str, answer: render.Answer) -> render.Answer:
    """Never let stdout that the tool would read as plain text go out with exit 0.

    Claude Code and Cursor read every hook answer as JSON, and Codex reads policy answers
    as JSON. Plain stdout is only valid for Codex and Kiro context answers.
    """
    if answer.code != 0 or not answer.stdout:
        return answer
    wants_json = tool in ("claude_code", "cursor") or (tool == "codex" and path == "policy")
    if not wants_json or _json_object(answer.stdout):
        return answer
    if path == "policy":
        return render.Answer(stderr=render.FAIL_CLOSED_REASON + "\n", code=2)
    return render.Answer()


def emit(answer: render.Answer, path: str, stdout: IO[str], stderr: IO[str]) -> int:
    """Write the answer in one piece and return the exit code.

    If stdout cannot be written in full on the policy path, the call is denied with
    stderr and exit 2, which every hooked tool reads as a block whatever stdout holds.
    """
    code = answer.code
    if answer.stdout:
        try:
            stdout.write(answer.stdout)
            stdout.flush()
        except (OSError, ValueError):
            _discard(stdout)
            if path != "policy":
                return 0
            answer = render.Answer(stderr=render.FAIL_CLOSED_REASON + "\n", code=2)
            code = 2
    if answer.stderr:
        with contextlib.suppress(OSError, ValueError):
            stderr.write(answer.stderr)
            stderr.flush()
    return code


def _discard(stream: IO[str]) -> None:
    """Close a broken stdout so the interpreter does not flush it again at exit."""
    with contextlib.suppress(OSError, ValueError):
        stream.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Process entry point."""
    return run(sys.argv[1:] if argv is None else argv, sys.stdin.buffer, sys.stdout, sys.stderr)


def dump_event(tool: str, raw_event: str, path: str, raw: bytes) -> str:
    """Normalize and return JSON, for fixtures and debugging."""
    return json.dumps(normalize(tool, raw_event, path, raw), indent=2, sort_keys=True)
