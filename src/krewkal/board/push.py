"""Board posts pushed into an agent's context (mcp-tools.md section 5.2, ADR 0029).

The board was pull-only: an agent saw another agent's post only if it called ``inbox``,
and in the value benchmark later subagents rarely did. So the daemon also hands unread
posts to agents through the same context hooks that carry approved lessons:

- **At session and subagent start** (``hook.context`` for ``session_start`` and
  ``subagent_start``): the run's newest unread posts of the pushed kinds, up to
  ``board.push.max_posts`` posts and ``max_chars`` characters.
- **Mid-run** (``hook.context`` for ``post_tool``, which the shim sends after a Claude
  Code ``PostToolUse``): posts that arrived since the last push, as a short digest, at
  most once every ``digest_every_calls`` tool calls of that agent, within
  ``digest_max_posts`` and ``digest_max_chars``.

Delivery rules are those of ``inbox``: each post is re-checked with the current safety
checks at delivery (a post that fails is latched as withheld), a post from a revoked
author is withheld, and a flagged post keeps its ``scan="flag"`` mark. A withheld post is
**never pushed**, not even as a marker: pushed text is unasked-for, so a withheld post is
left out and only counted, as for injected lessons. ``inbox`` still shows its marker.

The reader is the registered agent whose MCP session has the same tool and session id
(and the same agent id, or the event is from the top-level agent); otherwise the hook
identity (tool, session id, agent id) is its own reader. A pushed post is pushed to the
same reader once. For a registered reader it also counts as read: ``inbox`` does not
hand it out again.

Each push writes one ``post.delivered`` record per post (``krewkal.post.channel: push``)
and one ``inbox.read`` record (``krewkal.inbox.source: push``). If a record cannot be
written, nothing is pushed. The context path fails open, so every error here means
"no posts".
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from krewkal.board.posts import KINDS, addressed_to
from krewkal.board.run import Member, Run, RunState
from krewkal.board.service import (
    BATCH,
    CURSOR_PREFIX,
    PUSHED_PREFIX,
    delivery_view,
    mark_delivered,
    pushed_ids,
)
from krewkal.core.handlers import pinned_policy_doc
from krewkal.core.seams import DAEMON, Actor
from krewkal.guard.quoting import PREAMBLE, render

if TYPE_CHECKING:
    from krewkal.core.daemon import Daemon

DEFAULT_KINDS: tuple[str, ...] = ("finding", "blocked", "handoff", "question", "done")
DEFAULT_MAX_POSTS = 8
DEFAULT_MAX_CHARS = 3000
DEFAULT_EVERY = 5
DEFAULT_DIGEST_POSTS = 3
DEFAULT_DIGEST_CHARS = 1500
MAX_POSTS = 20
MAX_CHARS = 6000
MAX_EVERY = 200
MAX_DIGEST_POSTS = 10
MAX_DIGEST_CHARS = 3000
#: Post ids remembered per reader; older ones fall off (a run rarely has this many).
MAX_SEEN = 2000
START_EVENTS = frozenset({"session_start", "subagent_start"})
DIGEST_EVENTS = frozenset({"post_tool"})
START_HEADER = (
    "Posts from other agents in this KrewKal run that you have not seen ({shown} shown, "
    "newest last; call the KrewKal inbox tool for the rest):"
)
DIGEST_HEADER = "New posts from other agents in this KrewKal run since your last update:"
_MAIN_IDS = frozenset({"main", "unknown"})


@dataclass(frozen=True)
class PushLimits:
    """``board.push`` from the run's pinned policy, with defaults."""

    enabled: bool = True
    max_posts: int = DEFAULT_MAX_POSTS
    max_chars: int = DEFAULT_MAX_CHARS
    digest_every_calls: int = DEFAULT_EVERY
    digest_max_posts: int = DEFAULT_DIGEST_POSTS
    digest_max_chars: int = DEFAULT_DIGEST_CHARS
    kinds: tuple[str, ...] = DEFAULT_KINDS


def limits_from_policy(policy_doc: Mapping[str, Any] | None) -> PushLimits:
    """The run's push limits. ``enabled: false`` or 0 posts or characters turns a path off."""
    board = policy_doc.get("board") if isinstance(policy_doc, Mapping) else None
    push = board.get("push") if isinstance(board, Mapping) else None
    if not isinstance(push, Mapping):
        return PushLimits()

    def _bounded(key: str, default: int, low: int, top: int) -> int:
        value = push.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            return default
        return max(low, min(value, top))

    kinds = push.get("kinds")
    picked = DEFAULT_KINDS
    if isinstance(kinds, list) and all(isinstance(k, str) for k in kinds):
        picked = tuple(k for k in KINDS if k in kinds)
    return PushLimits(
        enabled=push.get("enabled", True) is not False,
        max_posts=_bounded("max_posts", DEFAULT_MAX_POSTS, 0, MAX_POSTS),
        max_chars=_bounded("max_chars", DEFAULT_MAX_CHARS, 0, MAX_CHARS),
        digest_every_calls=_bounded("digest_every_calls", DEFAULT_EVERY, 1, MAX_EVERY),
        digest_max_posts=_bounded("digest_max_posts", DEFAULT_DIGEST_POSTS, 0, MAX_DIGEST_POSTS),
        digest_max_chars=_bounded("digest_max_chars", DEFAULT_DIGEST_CHARS, 0, MAX_DIGEST_CHARS),
        kinds=picked,
    )


@dataclass(frozen=True)
class Reader:
    """Who a push is for: a registered member, or a bare hook identity."""

    key: str
    member: Member | None

    @property
    def ref(self) -> str:
        """The agent ref posts are addressed to; a hook identity has none."""
        return self.member.agent_ref if self.member is not None else ""

    @property
    def actor(self) -> Actor:
        if self.member is None:
            return DAEMON
        return Actor(kind="agent", agent_ref=self.member.agent_ref, tool=self.member.tool)


def reader_for(run: Run, event: Mapping[str, Any]) -> Reader:
    """The member with the event's tool and session id, else the hook identity."""
    tool = str(event.get("tool", ""))
    session = str(event.get("session_id", ""))
    agent = str(event.get("agent_id", "unknown"))
    for member in run.members:
        if member.status != "active" or (member.tool, member.session_id) != (tool, session):
            continue
        if member.reported_agent_id == agent or agent in _MAIN_IDS:
            return Reader(member.agent_ref, member)
    digest = hashlib.sha256(f"{tool}\0{session}\0{agent}".encode()).hexdigest()[:32]
    return Reader(f"hook_{digest}", None)


def _seen_key(run: Run, reader: Reader) -> str:
    return f"{PUSHED_PREFIX}{run.run_id}:{reader.key}"


def _remember(daemon: Daemon, run: Run, reader: Reader, ids: list[str]) -> None:
    key = _seen_key(run, reader)
    old = daemon.store.meta_get(key)
    try:
        seen = [v for v in json.loads(old) if isinstance(v, str)] if old else []
    except (ValueError, TypeError):
        seen = []
    seen += [i for i in ids if i not in seen]
    daemon.store.meta_set(key, json.dumps(seen[-MAX_SEEN:]))


def unread(daemon: Daemon, run: Run, reader: Reader, kinds: tuple[str, ...]) -> list[Any]:
    """Posts of ``kinds`` addressed to the reader that it has not read or been pushed."""
    seen = pushed_ids(daemon, run.run_id, reader.key)
    start = 0
    if reader.member is not None:
        start = int(daemon.store.meta_get(CURSOR_PREFIX + reader.ref) or 0)
    found: list[Any] = []
    after = start
    while True:
        batch = daemon.store.list_content_meta(
            "post", run_id=run.run_id, after_rid=after, limit=BATCH
        )
        if not batch:
            break
        for meta in batch:
            after = meta.rid
            post = meta.attrs["post"]
            if post["post_id"] in seen or post["kind"] not in kinds:
                continue
            author = str(meta.attrs["author"])
            if reader.member is None and post["to"] != "run":
                continue  # a list names agent refs; a bare hook identity has none
            if reader.member is not None and not addressed_to(post["to"], reader.ref, author):
                continue
            found.append(meta)
    return found


@dataclass(frozen=True)
class Push:
    """What one push hands out."""

    text: str
    post_ids: tuple[str, ...]
    withheld: int
    more: bool


def _select(  # noqa: PLR0913 - keyword-only limits
    daemon: Daemon,
    run: Run,
    reader: Reader,
    *,
    kinds: tuple[str, ...],
    max_posts: int,
    max_chars: int,
    header: str,
) -> tuple[Push, list[tuple[str, dict[str, Any], str]]]:
    """Newest unread posts that fit: the push and the picked posts."""
    candidates = unread(daemon, run, reader, kinds)
    now = daemon.clock.now()
    fixed = len(header) + 16 + len(PREAMBLE) + 4
    used = fixed
    picked: list[tuple[str, dict[str, Any], str]] = []
    withheld = 0
    skipped = False
    for meta in reversed(candidates):  # newest first, so the budget keeps recent posts
        if len(picked) >= max_posts:
            skipped = True
            break
        item, quoted = delivery_view(daemon, run, reader.ref, (meta.item_id, meta.attrs), now)
        if item["withheld"] is not None:
            withheld += 1
            continue
        block = render(quoted)
        if used + len(block) + 2 > max_chars:
            skipped = True
            continue
        picked.append((meta.item_id, item, block))
        used += len(block) + 2
    picked.reverse()
    if not picked:
        return Push("", (), withheld, skipped), []
    head = header.format(shown=len(picked))
    text = "\n\n".join([head, PREAMBLE, *(block for _, _, block in picked)])
    ids = tuple(item["post_id"] for _, item, _ in picked)
    return Push(text, ids, withheld, skipped), picked


def _record(  # noqa: PLR0913 - keyword-only facts about one push
    daemon: Daemon,
    run: Run,
    reader: Reader,
    *,
    event: Mapping[str, Any],
    push: Push,
    picked: list[tuple[str, dict[str, Any], str]],
) -> None:
    """One ``post.delivered`` per pushed post and one ``inbox.read`` for the push."""
    actor = reader.actor.to_dict()
    for _item_id, item, _ in picked:
        daemon.records.append(
            "post.delivered",
            actor=actor,
            attrs={
                "krewkal.post.id": item["post_id"],
                "krewkal.post.withheld": None,
                "krewkal.post.author": item["from"],
                "krewkal.scan.result": item.get("scan", "pass"),
                "krewkal.post.channel": "push",
            },
            run_id=run.run_id,
        )
    attrs: dict[str, Any] = {
        "krewkal.inbox.delivered": len(push.post_ids),
        "krewkal.inbox.withheld": push.withheld,
        "krewkal.inbox.more": push.more,
        "krewkal.inbox.source": "push",
        "krewkal.inbox.trigger": str(event.get("event")),
        "krewkal.post.ids": list(push.post_ids)[:32],
    }
    if reader.member is None:
        attrs["gen_ai.agent.id"] = str(event.get("agent_id", "unknown"))[:128]
    daemon.records.append("inbox.read", actor=actor, attrs=attrs, run_id=run.run_id)


def _due(daemon: Daemon, run: Run, reader: Reader, every: int) -> bool:
    """Count this agent's tool call; True on every ``every``-th call."""
    counters: dict[str, int] = daemon.hook_state.scratch.setdefault("push_calls", {})
    key = f"{run.run_id}:{reader.key}"
    calls = counters.get(key, 0) + 1
    if calls < every:
        counters[key] = calls
        return False
    counters[key] = 0
    return True


def _path(
    daemon: Daemon, run: Run, reader: Reader, event: Mapping[str, Any], limits: PushLimits
) -> tuple[int, int, str] | None:
    """Posts, characters and header for this event; None when nothing is due."""
    name = event.get("event")
    if name in START_EVENTS:
        return limits.max_posts, limits.max_chars, START_HEADER
    if name in DIGEST_EVENTS and _due(daemon, run, reader, limits.digest_every_calls):
        return limits.digest_max_posts, limits.digest_max_chars, DIGEST_HEADER
    return None


def post_context(daemon: Daemon, run: Run, event: Mapping[str, Any], budget: int) -> str:
    """Context provider for ``hook.context``: unread board posts for an active run.

    Returns "" when the run is not active, push is off, nothing is unread, or a record
    cannot be written.
    """
    limits = limits_from_policy(pinned_policy_doc(daemon, run))
    if run.state is not RunState.ACTIVE or not limits.enabled:
        return ""
    reader = reader_for(run, event)
    chosen = _path(daemon, run, reader, event, limits)
    if chosen is None:
        return ""
    max_posts, max_chars, header = chosen[0], min(chosen[1], budget), chosen[2]
    if max_posts <= 0 or max_chars <= 0:
        return ""
    with daemon.store.lock:
        push, picked = _select(
            daemon,
            run,
            reader,
            kinds=limits.kinds,
            max_posts=max_posts,
            max_chars=max_chars,
            header=header,
        )
        if not picked:
            return ""
        try:
            _record(daemon, run, reader, event=event, push=push, picked=picked)
        except Exception:
            return ""
        _remember(daemon, run, reader, list(push.post_ids))
    for item_id, _item, _ in picked:
        mark_delivered(daemon, item_id, reader.ref or reader.key)
    return push.text
