"""Validators for recorder objects, including the content-free audit rule.

These mirror docs/contracts/record.schema.json without a runtime JSON Schema dependency.
They are at least as strict as the schema: for example, patterns must match the whole
string, so a trailing newline that a ``$`` anchor would let through is refused here.
Tests check them against the schema with fixed examples and generated records.

The content-free rule (recorder.md section 2.1): attribute keys come from a fixed set of
namespaces and never name content (``body``, ``text``, ``prompt`` and so on); values are
short printable ASCII strings, integers that a double holds exactly, booleans, null or short arrays;
no floats anywhere. Printable ASCII and the integer range keep canonical JSON byte-identical to
RFC 8785 (JCS), so verifiers in other languages compute the same hashes.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final, TypeGuard

from krewkal.recorder.canonical import MAX_SAFE_INT

__all__ = [
    "ACTOR_KINDS",
    "RECORD_TYPES",
    "RecordRejectedError",
    "RecorderUnavailableError",
    "attr_errors",
    "checkpoint_errors",
    "key_entry_errors",
    "manifest_errors",
    "record_errors",
    "require_valid_record",
]

_ULID: Final = "[0-9A-HJKMNP-TV-Z]{26}"
_RE_CHAIN: Final = re.compile(f"chn_{_ULID}")
_RE_RECORD_ID: Final = re.compile(f"rec_{_ULID}")
_RE_RUN: Final = re.compile(f"run_{_ULID}")
_RE_AGENT: Final = re.compile(f"agt_{_ULID}")
_RE_BUNDLE: Final = re.compile(f"bdl_{_ULID}")
_RE_TS: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{3})?Z")
_RE_SHA: Final = re.compile(r"sha256:[0-9a-f]{64}")
_RE_KEY_ID: Final = re.compile(r"ed25519:[0-9a-f]{16}")
_RE_SIG: Final = re.compile(r"[A-Za-z0-9_-]{86}")
_RE_PUB: Final = re.compile(r"[A-Za-z0-9_-]{43}")
_RE_ATTR_NAME: Final = re.compile(r"(gen_ai|krewkal|file|process|server|error)\.[a-z0-9_.]{1,80}")
_RE_CONTENT_NAME: Final = re.compile(
    r"(^|\.)(body|text|content|prompt|message|messages|arguments|args|input|output"
    r"|completion|subject|query)$"
)
_RE_BUNDLE_PATH: Final = re.compile(r"(?!/)(?!.*(^|/)\.\.(/|$))[A-Za-z0-9_./-]{1,200}")

ZERO: Final = "sha256:" + "0" * 64

RECORD_TYPES: Final = frozenset(
    {
        "daemon.started",
        "daemon.stopped",
        "heartbeat",
        "heartbeat.gap",
        "chain.gap",
        "run.started",
        "run.state_changed",
        "run.acceptance_checked",
        "run.summarized",
        "run.task_set",
        "run.expired_auto_fallback",
        "agent.registered",
        "agent.revoked",
        "decision",
        "alert",
        "incident",
        "post.created",
        "post.withheld",
        "post.delivered",
        "inbox.read",
        "lesson.kept",
        "lesson.promoted",
        "lesson.rejected",
        "lesson.recalled",
        "policy.applied",
        "approval.requested",
        "approval.granted",
        "approval.denied",
        "presence.checked",
        "key.rotated",
        "checkpoint",
        "anchor.pushed",
        "anchor.failed",
        "judge.verdict",
        "judge.error",
        "box.denied",
        "export.created",
        "tool.connected",
        "usage.recorded",
        "trial.started",
        "trial.ended",
    }
)
ACTOR_KINDS: Final = frozenset({"agent", "person", "daemon", "box", "judge"})
TOOLS: Final = frozenset(
    {"claude_code", "codex", "cursor", "kiro_cli", "kiro_crew", "strands", "sdk", "unknown"}
)
CHECKPOINT_REASONS: Final = frozenset(
    {"interval", "count", "state_change", "incident", "shutdown", "export", "rotation"}
)
SCRUB_PRESETS: Final = frozenset({"none", "standard", "strict"})

_RECORD_KEYS: Final = frozenset(
    {"schema", "chain_id", "seq", "record_id", "ts", "run_id", "type", "actor", "attrs"}
    | {"prev", "hash"}
)
_RECORD_REQUIRED: Final = _RECORD_KEYS - {"run_id"}
_CHECKPOINT_KEYS: Final = frozenset(
    {"schema", "chain_id", "seq", "head_hash", "ts", "key_id", "prev_checkpoint", "reason", "sig"}
)
_KEY_KEYS: Final = frozenset(
    {"schema", "chain_id", "key_id", "public_key", "created_at", "replaces", "signed_by", "sig"}
)
_MANIFEST_KEYS: Final = frozenset(
    {"schema", "bundle_id", "created_at", "created_by", "chain_id", "run_id", "record_range"}
    | {"scrub", "files", "key_id", "encryption"}
)

MAX_ATTRS: Final = 48
MAX_STRING: Final = 256
MAX_ARRAY: Final = 32
MAX_ARRAY_STRING: Final = 128


class RecorderUnavailableError(RuntimeError):
    """The chain could not be appended. Callers map it to ``recorder_unavailable`` (1019)."""


class RecordRejectedError(RecorderUnavailableError):
    """A record failed validation, for example because it carries content. Never written."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _printable(text: str) -> bool:
    """True for strings of printable ASCII (space to tilde) only.

    Python's ASCII-escaped JSON and RFC 8785 agree on these characters; they differ on
    DEL and on non-ASCII text, so records never hold either.
    """
    return all(" " <= char <= "~" for char in text)


def _match(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _keys(obj: Mapping[str, Any], allowed: frozenset[str], required: frozenset[str]) -> list[str]:
    errors = [f"unknown field {k!r}" for k in sorted(set(obj) - allowed)]
    errors += [f"missing field {k!r}" for k in sorted(required - set(obj))]
    return errors


def _check(errors: list[str], ok: bool, message: str) -> None:
    if not ok:
        errors.append(message)


def attr_errors(attrs: Any) -> list[str]:
    """Return content-free rule violations for an ``attrs`` object (empty if valid)."""
    if not isinstance(attrs, dict):
        return ["attrs must be an object"]
    errors: list[str] = []
    if len(attrs) > MAX_ATTRS:
        errors.append(f"attrs has {len(attrs)} keys, more than {MAX_ATTRS}")
    for name, value in attrs.items():
        if not _match(_RE_ATTR_NAME, name):
            errors.append(f"attr name {name!r} is not in an allowed namespace")
            continue
        if _RE_CONTENT_NAME.search(name):
            errors.append(f"attr name {name!r} names content, which records never hold")
            continue
        errors.extend(_value_errors(name, value))
    return errors


def _value_errors(name: str, value: Any) -> list[str]:
    problem: str | None = None
    if isinstance(value, float):
        problem = "is a float; use integer units"
    elif isinstance(value, str):
        if len(value) > MAX_STRING:
            problem = f"is a string longer than {MAX_STRING} characters"
        elif not _printable(value):
            problem = "is not printable ASCII"
    elif _is_int(value) and abs(value) > MAX_SAFE_INT:
        problem = "is an integer beyond 2**53 - 1"
    elif isinstance(value, list):
        problem = _array_problem(value)
    elif not (value is None or isinstance(value, bool) or _is_int(value)):
        problem = f"has a value of type {type(value).__name__}"
    return [] if problem is None else [f"attr {name!r} {problem}"]


def _array_problem(items: list[Any]) -> str | None:
    if len(items) > MAX_ARRAY:
        return f"has more than {MAX_ARRAY} items"
    for item in items:
        if isinstance(item, str):
            if len(item) > MAX_ARRAY_STRING or not _printable(item):
                return f"has an item longer than {MAX_ARRAY_STRING} or not printable ASCII"
        elif not _is_int(item) or abs(item) > MAX_SAFE_INT:
            return "has an item that is not a short string or integer"
    return None


def _actor_errors(actor: Any) -> list[str]:
    if not isinstance(actor, dict):
        return ["actor must be an object"]
    errors = _keys(actor, frozenset({"kind", "agent_ref", "tool", "os_user"}), frozenset({"kind"}))
    kind = actor.get("kind")
    _check(errors, kind in ACTOR_KINDS, f"actor.kind {kind!r} is not allowed")
    if "agent_ref" in actor:
        _check(errors, _match(_RE_AGENT, actor["agent_ref"]), "actor.agent_ref is malformed")
    if "tool" in actor:
        _check(errors, actor["tool"] in TOOLS, "actor.tool is not a known tool")
    if "os_user" in actor:
        user = actor["os_user"]
        ok = isinstance(user, str) and len(user) <= 64 and _printable(user)
        _check(errors, ok, "actor.os_user must be printable ASCII, at most 64 characters")
    if kind == "agent":
        _check(errors, {"agent_ref", "tool"} <= set(actor), "agent actor needs agent_ref and tool")
    if kind == "person":
        _check(errors, "os_user" in actor, "person actor needs os_user")
    return errors


def record_errors(record: Any) -> list[str]:
    """Return every schema violation of one record (empty if valid)."""
    if not isinstance(record, dict):
        return ["record must be an object"]
    errors = _keys(record, _RECORD_KEYS, _RECORD_REQUIRED)
    get = record.get
    _check(errors, get("schema") == "krewkal.record/1", "schema must be krewkal.record/1")
    _check(errors, _match(_RE_CHAIN, get("chain_id")), "chain_id is malformed")
    seq = get("seq")
    _check(errors, _is_int(seq) and seq >= 0, "seq must be a non-negative integer")
    _check(errors, _match(_RE_RECORD_ID, get("record_id")), "record_id is malformed")
    _check(errors, _match(_RE_TS, get("ts")), "ts is malformed")
    if "run_id" in record:
        _check(errors, _match(_RE_RUN, get("run_id")), "run_id is malformed")
    _check(errors, get("type") in RECORD_TYPES, f"type {get('type')!r} is not allowed")
    if "actor" in record:
        errors.extend(_actor_errors(get("actor")))
    if "attrs" in record:
        errors.extend(attr_errors(get("attrs")))
    _check(errors, _match(_RE_SHA, get("prev")), "prev is malformed")
    _check(errors, _match(_RE_SHA, get("hash")), "hash is malformed")
    if seq == 0 and _is_int(seq):
        _check(errors, get("prev") == ZERO, "seq 0 must have the zero prev hash")
        _check(errors, get("type") == "daemon.started", "seq 0 must be daemon.started")
    return errors


def require_valid_record(record: Any) -> None:
    """Raise :class:`RecordRejectedError` if ``record`` is not a valid record."""
    errors = record_errors(record)
    if errors:
        raise RecordRejectedError(errors)


def checkpoint_errors(checkpoint: Any) -> list[str]:
    """Return every schema violation of one checkpoint (empty if valid)."""
    if not isinstance(checkpoint, dict):
        return ["checkpoint must be an object"]
    errors = _keys(checkpoint, _CHECKPOINT_KEYS, _CHECKPOINT_KEYS - {"reason"})
    get = checkpoint.get
    _check(errors, get("schema") == "krewkal.checkpoint/1", "schema must be krewkal.checkpoint/1")
    _check(errors, _match(_RE_CHAIN, get("chain_id")), "chain_id is malformed")
    seq = get("seq")
    _check(errors, _is_int(seq) and seq >= 0, "seq must be a non-negative integer")
    _check(errors, _match(_RE_SHA, get("head_hash")), "head_hash is malformed")
    _check(errors, _match(_RE_TS, get("ts")), "ts is malformed")
    _check(errors, _match(_RE_KEY_ID, get("key_id")), "key_id is malformed")
    _check(errors, _match(_RE_SHA, get("prev_checkpoint")), "prev_checkpoint is malformed")
    if "reason" in checkpoint:
        _check(errors, get("reason") in CHECKPOINT_REASONS, "reason is not allowed")
    _check(errors, _match(_RE_SIG, get("sig")), "sig is malformed")
    return errors


def key_entry_errors(entry: Any) -> list[str]:
    """Return every schema violation of one key entry (empty if valid)."""
    if not isinstance(entry, dict):
        return ["key entry must be an object"]
    errors = _keys(entry, _KEY_KEYS, _KEY_KEYS - {"replaces"})
    get = entry.get
    _check(errors, get("schema") == "krewkal.key/1", "schema must be krewkal.key/1")
    _check(errors, _match(_RE_CHAIN, get("chain_id")), "chain_id is malformed")
    _check(errors, _match(_RE_KEY_ID, get("key_id")), "key_id is malformed")
    _check(errors, _match(_RE_PUB, get("public_key")), "public_key is malformed")
    _check(errors, _match(_RE_TS, get("created_at")), "created_at is malformed")
    if "replaces" in entry:
        _check(errors, _match(_RE_KEY_ID, get("replaces")), "replaces is malformed")
    _check(errors, _match(_RE_KEY_ID, get("signed_by")), "signed_by is malformed")
    _check(errors, _match(_RE_SIG, get("sig")), "sig is malformed")
    return errors


def manifest_errors(manifest: Any) -> list[str]:
    """Return every schema violation of a bundle manifest (empty if valid)."""
    if not isinstance(manifest, dict):
        return ["manifest must be an object"]
    errors = _keys(manifest, _MANIFEST_KEYS, _MANIFEST_KEYS)
    get = manifest.get
    _check(errors, get("schema") == "krewkal.bundle/1", "schema must be krewkal.bundle/1")
    _check(errors, _match(_RE_BUNDLE, get("bundle_id")), "bundle_id is malformed")
    _check(errors, _match(_RE_TS, get("created_at")), "created_at is malformed")
    by = get("created_by")
    ok_by = isinstance(by, str) and len(by) <= 64 and _printable(by)
    _check(errors, ok_by, "created_by must be printable ASCII, at most 64 characters")
    _check(errors, _match(_RE_CHAIN, get("chain_id")), "chain_id is malformed")
    _check(errors, _match(_RE_RUN, get("run_id")), "run_id is malformed")
    rng = get("record_range")
    ok_range = (
        isinstance(rng, dict)
        and set(rng) == {"from_seq", "to_seq"}
        and all(_is_int(rng[k]) and rng[k] >= 0 for k in rng)
    )
    _check(errors, ok_range, "record_range is malformed")
    _check(errors, get("scrub") in SCRUB_PRESETS, "scrub is not allowed")
    _check(errors, _match(_RE_KEY_ID, get("key_id")), "key_id is malformed")
    _check(errors, get("encryption") in {"none", "age"}, "encryption is not allowed")
    files = get("files")
    if not isinstance(files, list) or not 1 <= len(files) <= 10000:
        errors.append("files must be a list of 1 to 10000 entries")
        return errors
    for item in files:
        ok = (
            isinstance(item, dict)
            and set(item) == {"path", "sha256", "bytes"}
            and _match(_RE_BUNDLE_PATH, item["path"])
            and _match(_RE_SHA, item["sha256"])
            and _is_int(item["bytes"])
            and item["bytes"] >= 0
        )
        if not ok:
            errors.append(f"files entry {item!r} is malformed")
    return errors
