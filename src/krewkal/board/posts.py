"""Typed posts: input checks, addressing and near-duplicate detection (docs/contracts/post.md).

This module is pure: no store, no clock, no records. :mod:`krewkal.board.service` does
the I/O. What lives here:

- :func:`validate_input`: post.md section 2. Size first (``too_large``), then the schema
  (``invalid_params``; an ``author`` key or any other unknown key fails here), then the
  run-bound rules: the task id (``task_mismatch``), recipients that are members of the
  run, a body limit the policy may lower, and path attachments inside the workspace.
- :func:`addressed_to` and :func:`to_label`: who reads a post and how the ``to``
  attribute is shown to one reader. There is no hidden-recipient field, so every reader
  sees the full list.
- :func:`shingles` and :func:`similarity`: the near-duplicate measure behind the
  repetition alert and the copy depth (threat model S4). Word 3-shingles and Jaccard
  similarity; the threshold is an unmeasured starting value.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Collection, Mapping
from typing import Any

from krewkal.core.errors import ApiError
from krewkal.core.schemas import problems

POST_SCHEMA = "krewkal.post/1"
MAX_POST_BYTES = 16 * 1024
MAX_BODY_CHARS = 4000
KINDS = ("claim", "status", "finding", "blocked", "handoff", "question", "done")

#: Near-duplicate threshold (percent Jaccard over word 3-shingles). Unmeasured.
NEAR_DUPLICATE_PCT = 60
#: Texts with fewer shingles than this are too short to compare ("tests pass").
MIN_SHINGLES = 6
#: How many earlier posts in the run each new post is compared with.
DUPLICATE_WINDOW = 200

_WORD = re.compile(r"[a-z0-9]+")


def max_body_chars(policy_doc: Mapping[str, Any] | None) -> int:
    """The body limit: 4,000 characters, or lower when the policy sets ``board.max_body_chars``."""
    board = (policy_doc or {}).get("board")
    if isinstance(board, Mapping):
        value = board.get("max_body_chars")
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < MAX_BODY_CHARS:
            return value
    return MAX_BODY_CHARS


def _inside(root: str, rel: str) -> bool:
    real_root = os.path.realpath(root)
    target = os.path.realpath(os.path.join(real_root, rel))
    return target == real_root or target.startswith(real_root.rstrip("/") + "/")


class AddressingError(ValueError):
    """A ``to`` mistake, with a message that tells the agent what to do."""

    def __init__(self, message: str, problem: str) -> None:
        super().__init__(message)
        self.problem = problem


HANDOFF_NEEDS_AGENTS = (
    "a handoff names the agents it hands work to: set 'to' to a list of agent refs "
    "(agt_...) of this run's members. Call run_status to see the members and their "
    "agent refs. To tell the whole run, use kind 'status' with to 'run' or no 'to'."
)


def normalize_to(raw: Any) -> Any:
    """Read the forms agents actually send for ``to`` (ADR 0022).

    ``"run"``, ``["run"]``, a quoted ``'"run"'`` and a JSON-encoded list in a string all
    mean what they say. Anything else is returned unchanged for the schema to judge.
    """
    if not isinstance(raw, Mapping) or "to" not in raw:
        return raw
    to = raw["to"]
    if isinstance(to, str):
        text = to.strip()
        if text[:1] in ('"', "["):
            try:
                decoded = json.loads(text)
            except ValueError:
                decoded = None
            to = decoded if isinstance(decoded, str | list) else text
        else:
            to = text
        if isinstance(to, str) and to.lower() == "run":
            to = "run"
    if isinstance(to, list) and to and all(isinstance(r, str) and r.lower() == "run" for r in to):
        to = "run"
    if isinstance(to, list):
        to = [r.strip() if isinstance(r, str) else r for r in to]
    return {**raw, "to": to}


def check_addressing(post: Mapping[str, Any]) -> None:
    """Clear errors for the addressing mistakes agents make, before the schema's."""
    to = post.get("to", "run")
    if post.get("kind") == "handoff" and (to == "run" or "to" not in post):
        raise AddressingError(
            HANDOFF_NEEDS_AGENTS, "to: a handoff needs a list of agent refs, not the whole run"
        )
    if isinstance(to, list) and any(isinstance(r, str) and r.lower() == "run" for r in to):
        raise AddressingError(
            "'to' is either 'run' (every member) or a list of agent refs, not both",
            "to: 'run' cannot be mixed with agent refs",
        )


def validate_input(
    raw: Any,
    *,
    task_id: str,
    members: Collection[str],
    workspace_root: str,
    body_limit: int = MAX_BODY_CHARS,
) -> dict[str, Any]:
    """Check one ``post_input`` against post.md section 2 and return a normalized copy.

    ``members`` are the agent refs of the run's active members. Raises ``ApiError``.
    """
    try:
        size = len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ApiError("invalid_params", "post must be a JSON object") from exc
    if size > MAX_POST_BYTES:
        raise ApiError("too_large", f"the post is {size} bytes; the limit is {MAX_POST_BYTES}")
    raw = normalize_to(raw)
    if isinstance(raw, Mapping):
        try:
            check_addressing(raw)
        except AddressingError as exc:
            raise ApiError("invalid_params", str(exc), problems=[exc.problem]) from exc
    found = problems("post", raw, "post_input")
    if found:
        raise ApiError("invalid_params", "the post is not valid", problems=found[:16])
    post: dict[str, Any] = dict(raw)
    if post["task_id"] != task_id:
        raise ApiError(
            "task_mismatch", f"task_id must be this run's task ({task_id})", task_id=task_id
        )
    body = post.get("body", "")
    if len(body) > body_limit:
        raise ApiError(
            "invalid_params",
            f"the body is {len(body)} characters; this run allows {body_limit}",
            problems=[f"body: longer than {body_limit} characters"],
        )
    to = post.get("to", "run")
    if isinstance(to, list):
        outside = [ref for ref in to if ref not in members]
        if outside:
            raise ApiError(
                "invalid_params",
                "every recipient must be an active member of this run; call run_status to "
                "see the members' agent refs",
                problems=[f"to: {ref} is not a member of this run" for ref in outside[:16]],
            )
    for item in post.get("attachments", []):
        if item["type"] == "path" and not _inside(workspace_root, item["ref"]):
            raise ApiError(
                "invalid_params",
                "a path attachment must resolve inside the workspace",
                problems=[f"attachments: {item['ref']} resolves outside the workspace"],
            )
    post["to"] = to
    post["body"] = body
    post["attachments"] = [dict(a) for a in post.get("attachments", [])]
    return post


def addressed_to(to: str | list[str], reader: str, author: str) -> bool:
    """True when ``reader`` should receive a post with ``to`` written by ``author``.

    ``run`` reaches every current member except the author; a list reaches exactly the
    agents it names. Membership is checked separately at delivery.
    """
    if reader == author:
        return False
    return to == "run" or (isinstance(to, list) and reader in to)


def to_label(to: str | list[str], reader: str) -> str:
    """The ``to`` attribute for one reader: ``run``, ``you``, or the full list with the
    reader shown as ``you`` (post.md section 5.2)."""
    if to == "run":
        return "run"
    refs = ["you" if ref == reader else ref for ref in to]
    if refs == ["you"]:
        return "you"
    return ",".join(refs)


def post_text(subject: str, body: str) -> str:
    """The text a near-duplicate check compares."""
    return f"{subject}\n{body}"


def shingles(text: str) -> frozenset[str]:
    """Word 3-shingles of lowercased letters and digits."""
    words = _WORD.findall(text.lower())
    if len(words) < 3:
        return frozenset()
    return frozenset(" ".join(words[i : i + 3]) for i in range(len(words) - 2))


def similarity(a: frozenset[str], b: frozenset[str]) -> int:
    """Jaccard similarity in whole percent (0 when either side is too short)."""
    if len(a) < MIN_SHINGLES or len(b) < MIN_SHINGLES:
        return 0
    return (100 * len(a & b)) // len(a | b)
