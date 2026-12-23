"""Board, inbox and lessons in the daemon (post.md, mcp-tools.md, local-api.md section 3).

Local API methods served here:

- agent side (decision socket, token required): ``post.create``, ``inbox.read``,
  ``lesson.keep``, ``lesson.recall``;
- person side (admin socket): ``lesson.promote`` (presence), ``lesson.reject``,
  ``lesson.list`` and ``board.read``.

Content (subjects, bodies, lesson text) is stored only in the encrypted store, and is
indexed only as keyed hashes. Records carry ids, kinds, sizes, hashes and scan results.

Posts on write (post.md section 3): run checks and caps, schema, safety checks with
channel ``a2a``, secret redaction, the near-duplicate check, then the record and the
store. On delivery (section 4): the reader's token, membership and run state are
checked again on every read, the post is re-checked with the current safety checks,
and a post that is withheld is delivered as a withheld marker, never dropped.

Near-duplicates (threat model S4): a post whose text is close to an earlier post by
another agent is linked to it, and its copy depth is the earlier post's depth plus one.
Each link raises a ``post_near_duplicate`` alert with the depth, so a self-spreading
message shows up as a chain of alerts. The check alerts; it does not edit or block.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator

from krewkal.board import lessons as lesson_rules
from krewkal.board.posts import (
    DUPLICATE_WINDOW,
    NEAR_DUPLICATE_PCT,
    POST_SCHEMA,
    addressed_to,
    max_body_chars,
    post_text,
    shingles,
    similarity,
    to_label,
    validate_input,
)
from krewkal.board.run import Member, Run, RunState
from krewkal.board.tool_schemas import INBOX_INPUT, RECALL_INPUT
from krewkal.core.errors import ApiError
from krewkal.core.handlers import pinned_policy_doc, post_drift
from krewkal.core.ids import iso_ms, new_id, parse_ts
from krewkal.core.seams import DAEMON, Actor
from krewkal.guard import (
    Channel,
    ScanResult,
    Verdict,
    check_fields,
    check_post,
    recheck_for_delivery,
)
from krewkal.guard.checks import verdict_for
from krewkal.guard.quoting import (
    QuotedLesson,
    QuotedPost,
    Withheld,
    render_delivery,
    render_lesson_delivery,
)
from krewkal.guard.result import stricter
from krewkal.judge import handlers as judge_handlers
from krewkal.judge.prompt import PostInput
from krewkal.recorder import content_hash

if TYPE_CHECKING:
    from krewkal.core.daemon import Context, Daemon, Handler

CURSOR_PREFIX = "inbox_cursor:"
#: Post ids pushed into a reader's context (krewkal.board.push), per run and reader.
PUSHED_PREFIX = "push_seen:"
BATCH = 200
NO_POSTS = "No new posts."
NO_LESSONS = "No approved lessons match."
_TRANSPORT_KEYS = frozenset({"client", "agent_token"})
_INBOX = Draft202012Validator(INBOX_INPUT)
_RECALL = Draft202012Validator(RECALL_INPUT)


# -- shared helpers ---------------------------------------------------------------------


def _args(params: Mapping[str, Any], validator: Draft202012Validator) -> dict[str, Any]:
    args = {k: v for k, v in params.items() if k not in _TRANSPORT_KEYS}
    errors = list(validator.iter_errors(args))
    if errors:
        found = [
            f"{'/'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.message[:160]}"
            for e in errors[:16]
        ]
        raise ApiError("invalid_params", "invalid arguments", problems=found)
    return args


def _record(  # noqa: PLR0913 - one record, keyword-only parts
    daemon: Daemon,
    record_type: str,
    *,
    run_id: str | None,
    attrs: Mapping[str, Any],
    actor: Actor = DAEMON,
    required: bool = True,
) -> None:
    try:
        daemon.records.append(record_type, actor=actor.to_dict(), attrs=attrs, run_id=run_id)
    except Exception as exc:
        if required:
            raise ApiError("recorder_unavailable", "the record could not be written") from exc


def _alert(daemon: Daemon, run_id: str | None, kind: str, **attrs: Any) -> None:
    _record(daemon, "alert", run_id=run_id, attrs={"error.type": kind, **attrs}, required=False)


def _agent(member: Member) -> Actor:
    return Actor(kind="agent", agent_ref=member.agent_ref, tool=member.tool)


def _person(ctx: Context) -> Actor:
    return Actor(kind="person", os_user=ctx.os_user[:64])


def _active_member(daemon: Daemon, ctx: Context) -> tuple[Run, Member]:
    """Re-authorise the caller on every call: valid token, active member, active run."""
    if ctx.token is None:
        raise ApiError("token_invalid", "this method needs an agent token")
    run, member = daemon.runs.authenticate(ctx.token)
    if run.state is not RunState.ACTIVE:
        raise ApiError("run_not_active", f"the run is {run.state.value}", state=run.state.value)
    return run, member


def _age_s(now: datetime, created_at: str) -> int:
    return max(0, int((now - parse_ts(created_at)).total_seconds()))


def _families(families: Any) -> list[str]:
    return [str(f)[:48] for f in list(families or [])[:16]]


def _ref_fields(attachments: Any) -> dict[str, str]:
    """Free-text attachment refs as named fields for the safety checks.

    A ``path`` ref is up to 256 characters of nearly free text that every reader gets in
    the quoted post, so it is checked like the subject and body. The other attachment
    types are fixed id or hash patterns.
    """
    return {
        f"attachments.{i}.ref": str(a.get("ref", ""))
        for i, a in enumerate(attachments or [])
        if isinstance(a, Mapping) and a.get("type") == "path"
    }


def _with_refs(scan: ScanResult, attachments: Any) -> tuple[ScanResult, dict[str, str], int]:
    """``scan`` widened by the checks on the attachment refs.

    Returns the combined result, the redacted refs by field name and how many secrets
    were redacted from the refs. The combined verdict is never weaker than ``scan``.
    """
    refs = _ref_fields(attachments)
    if not refs:
        return scan, {}, 0
    ref_scan, cleaned, redactions = check_fields(refs)
    if not ref_scan.findings:
        return scan, cleaned, len(redactions)
    merged = verdict_for((*scan.findings, *ref_scan.findings), Channel.A2A)
    families = tuple(dict.fromkeys((*scan.families, *merged.families)))
    combined = ScanResult(
        stricter(merged.verdict, scan.verdict),
        max(merged.score_pct, scan.score_pct),
        families,
        merged.findings,
    )
    return combined, cleaned, len(redactions)


def _delivery_scan(content: Mapping[str, Any]) -> ScanResult:
    """The current safety checks on a stored post: subject, body and attachment refs."""
    current = recheck_for_delivery(content["subject"], content["body"])
    return _with_refs(current, content.get("attachments"))[0]


# -- posts on write ---------------------------------------------------------------------


def _thread_for(daemon: Daemon, run: Run, reply_to: str | None, post_id: str) -> str:
    if reply_to is None:
        return post_id
    parent = daemon.store.list_content_meta(
        "post", run_id=run.run_id, attr_equals={"post_id": reply_to}, limit=1
    )
    if not parent:
        raise ApiError(
            "invalid_params",
            "reply_to must be a post in this run",
            problems=[f"reply_to: {reply_to} is not a post in this run"],
        )
    return str(parent[0].attrs["post"]["thread_id"])


def _copy_link(daemon: Daemon, run: Run, author: str, text: str) -> tuple[str, int, int] | None:
    """The earlier post by another agent this text is a near-copy of: (post_id, depth, pct).

    Posts the board delivered to ``author`` come first, because those are the ones the
    author can have copied from the board; among them the closest text wins, then the
    lowest depth. Only when none of them is close does a post the author never received
    count (the text came some other way). The depth is the source's depth plus one.
    """
    mine = shingles(text)
    best: tuple[int, int, int, str] | None = None
    for meta in daemon.store.list_content_meta(
        "post", run_id=run.run_id, newest_first=True, limit=DUPLICATE_WINDOW
    ):
        if meta.attrs.get("author") == author:
            continue
        item = daemon.store.get_content(meta.item_id)
        if item is None:
            continue
        content = json.loads(item.body)
        pct = similarity(mine, shingles(post_text(content["subject"], content["body"])))
        if pct < NEAR_DUPLICATE_PCT:
            continue
        seen = int(author in meta.attrs.get("delivered_to", []))
        depth = int(meta.attrs.get("copy_depth", 0))
        key = (seen, pct, -depth, meta.item_id)
        if best is None or key[:3] > best[:3]:
            best = key
    if best is None:
        return None
    _seen, pct, neg_depth, post_id = best
    return post_id, -neg_depth + 1, pct


def _check_task_file(daemon: Daemon, run: Run, member: Member) -> None:
    """On a ``done`` post, re-hash the task file; a change raises an alert."""
    try:
        sha = daemon.runs.task_loader.load(run.workspace_root, run.task.path).sha256
    except ApiError:
        sha = None
    if sha != run.task.sha256:
        _record(
            daemon,
            "alert",
            run_id=run.run_id,
            attrs={
                "error.type": "task_file_changed",
                "krewkal.rule.ids": ["builtin.task_file_changed"],
                "krewkal.task.sha256": run.task.sha256,
            },
            actor=_agent(member),
            required=False,
        )


RULES_SEVERITY = {"pass": "none", "flag": "medium", "quarantine": "high", "reject": "high"}
JUDGE_MISSING_KEY = "board_judge_missing_alerted"


def _judge_profile(daemon: Daemon, run: Run) -> str | None:
    """The judge profile the run's pinned policy names for posts (policy.md section 6)."""
    doc = pinned_policy_doc(daemon, run) or {}
    posts = (doc.get("judge") or {}).get("posts") or {}
    profile = posts.get("profile")
    return profile if isinstance(profile, str) and profile else None


def _judge(  # noqa: PLR0913 - keyword-only facts about one post
    daemon: Daemon,
    run: Run,
    *,
    kind: str,
    subject: str,
    body: str,
    scan_result: str,
    families: list[str],
) -> dict[str, Any] | None:
    """Run the policy's post judge before the post is stored (judge.md section 5).

    The review is synchronous and bounded by the judge's own timeout, so no reader can
    receive a post the judge has not seen; ``delivery_wait_ms`` is therefore unused
    (ADR 0019). Returns the stored ``judge`` object, or None when no judge is set. A
    missing profile turns the judge off for the run with one alert.
    """
    name = _judge_profile(daemon, run)
    if name is None:
        return None
    service = judge_handlers.state(daemon).service
    if name not in service.profiles:
        alerted: set[str] = daemon.integrations.setdefault(JUDGE_MISSING_KEY, set())
        if run.run_id not in alerted:
            alerted.add(run.run_id)
            _alert(daemon, run.run_id, "judge_profile_missing")
        return None
    outcome = service.review(
        name,
        PostInput(
            kind=kind,
            subject=subject,
            body=body,
            task_text=str((daemon.store.run_context(run.run_id) or {}).get("task_text", ""))[:4000],
            rules_fired=tuple(families),
            rules_severity=RULES_SEVERITY.get(scan_result, "none"),
        ),
        run_id=run.run_id,
    )
    verdict = outcome.verdict.verdict if outcome.verdict is not None else "error"
    return {
        "profile": name,
        "verdict": verdict,
        "severity": outcome.final_severity,
        "withhold": outcome.withheld,
    }


def post_create(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``post.create`` (post.md section 3)."""
    run, member = _active_member(daemon, ctx)
    run = daemon.runs.check_call(run.run_id, member.agent_ref, "post")
    policy = daemon.store.approved_policy(run.workspace_root_sha256)
    post = validate_input(
        params.get("post"),
        task_id=run.task.task_id,
        members={m.agent_ref for m in run.members if m.status == "active"},
        workspace_root=run.workspace_root,
        body_limit=max_body_chars(policy.doc if policy is not None else None),
    )
    checked = check_post(post["subject"], post["body"])
    scan, clean_refs, refs_redacted = _with_refs(checked.scan, post["attachments"])
    secrets = len(checked.redactions) + refs_redacted
    attachments = [
        {**a, "ref": clean_refs.get(f"attachments.{i}.ref", a["ref"])}
        for i, a in enumerate(post["attachments"])
    ]
    redacted = secrets > 0
    actor = _agent(member)
    if scan.verdict is Verdict.REJECT:
        _record(
            daemon,
            "alert",
            run_id=run.run_id,
            attrs={
                "error.type": "scan_rejected",
                "krewkal.scan.families": _families(scan.families),
            },
            actor=actor,
            required=False,
        )
        raise ApiError(
            "scan_rejected",
            "the safety checks refused this post; it was not stored",
            families=_families(scan.families),
        )
    now = daemon.clock.now()
    post_id = new_id("post", now)
    thread_id = _thread_for(daemon, run, post.get("reply_to"), post_id)
    content = {"subject": checked.subject, "body": checked.body, "attachments": attachments}
    sha = content_hash(content)
    author: dict[str, Any] = {
        "agent_ref": member.agent_ref,
        "tool": member.tool,
        "reported_agent_id": member.reported_agent_id,
    }
    if member.model is not None:
        author["model"] = member.model
    stored: dict[str, Any] = {
        "schema": POST_SCHEMA,
        "post_id": post_id,
        "run_id": run.run_id,
        "task_id": run.task.task_id,
        "kind": post["kind"],
        "to": post["to"],
        "thread_id": thread_id,
        "author": author,
        "created_at": iso_ms(now),
        "content_sha256": sha,
        "scan": scan.post_scan(),
    }
    if post.get("reply_to"):
        stored["reply_to"] = post["reply_to"]
    if scan.withheld is not None:
        stored["withheld"] = scan.withheld
    judged = _judge(
        daemon,
        run,
        kind=post["kind"],
        subject=checked.subject,
        body=checked.body,
        scan_result=str(scan.verdict),
        families=_families(scan.families),
    )
    if judged is not None:
        withhold = judged.pop("withhold")
        stored["judge"] = judged
        if withhold and "withheld" not in stored:
            stored["withheld"] = "judge"
    link = _copy_link(daemon, run, member.agent_ref, post_text(checked.subject, checked.body))
    attrs: dict[str, Any] = {
        "post": stored,
        "post_id": post_id,
        "author": member.agent_ref,
        "copy_depth": link[1] if link else 0,
    }
    if link is not None:
        attrs["copy_of"] = link[0]
    size = len(json.dumps(content, ensure_ascii=False).encode("utf-8"))
    with daemon.store.lock:
        _record(
            daemon,
            "post.created",
            run_id=run.run_id,
            attrs={
                "krewkal.post.id": post_id,
                "krewkal.post.kind": post["kind"],
                "krewkal.post.bytes": size,
                "krewkal.content_sha256": sha,
                "krewkal.scan.result": str(scan.verdict),
                "krewkal.scan.families": _families(scan.families),
                "krewkal.scan.secrets_redacted": secrets,
                "krewkal.post.copy_of": link[0] if link else None,
                "krewkal.post.copy_depth": link[1] if link else 0,
            },
            actor=actor,
        )
        daemon.store.put_content(
            post_id,
            "post",
            json.dumps(content, ensure_ascii=False),
            created_at=iso_ms(now),
            run_id=run.run_id,
            attrs=attrs,
        )
    _after_write(daemon, run, member, stored=stored, link=link, redacted=redacted)
    post_drift(daemon, run, stored, content)
    return {
        "post_id": post_id,
        "thread_id": thread_id,
        "scan": str(scan.verdict),
        "redacted": redacted,
    }


def _after_write(  # noqa: PLR0913 - keyword-only facts about one write
    daemon: Daemon,
    run: Run,
    member: Member,
    *,
    stored: Mapping[str, Any],
    link: tuple[str, int, int] | None,
    redacted: bool,
) -> None:
    """Alerts and records that follow a stored post. None of them edits the post."""
    post_id = stored["post_id"]
    result = stored["scan"]["result"]
    families = _families(stored["scan"]["families"])
    if result in ("flag", "quarantine"):
        _alert(
            daemon,
            run.run_id,
            f"post_{'flagged' if result == 'flag' else 'quarantined'}",
            **{"krewkal.post.id": post_id, "krewkal.scan.families": families},
        )
    if "withheld" in stored:
        _record(
            daemon,
            "post.withheld",
            run_id=run.run_id,
            attrs={
                "krewkal.post.id": post_id,
                "krewkal.post.withheld": stored["withheld"],
                "krewkal.post.stage": "write",
                "krewkal.scan.result": result,
                "krewkal.scan.families": families,
            },
            required=False,
        )
    if redacted:
        _alert(daemon, run.run_id, "secret_redacted", **{"krewkal.post.id": post_id})
    if link is not None:
        _alert(
            daemon,
            run.run_id,
            "post_near_duplicate",
            **{
                "krewkal.post.id": post_id,
                "krewkal.post.copy_of": link[0],
                "krewkal.post.copy_depth": link[1],
            },
        )
    if stored["kind"] == "done":
        _check_task_file(daemon, run, member)


# -- posts on delivery ------------------------------------------------------------------


def _parse_cursor(value: Any) -> int:
    if not isinstance(value, str) or not value.startswith("c_") or not value[2:].isdigit():
        raise ApiError("invalid_params", "cursor must be a value returned as next_cursor")
    return int(value[2:])


def _cursor(rid: int) -> str:
    return f"c_{rid:012d}"


def _withhold(
    daemon: Daemon, run_id: str, item_id: str, attrs: dict[str, Any], scan: ScanResult
) -> None:
    """Latch a delivery-time withhold: once withheld, a post stays withheld."""
    post = dict(attrs["post"])
    post["withheld"] = "safety_check"
    daemon.store.update_content_attrs(item_id, {**attrs, "post": post})
    _record(
        daemon,
        "post.withheld",
        run_id=run_id,
        attrs={
            "krewkal.post.id": attrs["post_id"],
            "krewkal.post.withheld": "safety_check",
            "krewkal.post.stage": "delivery",
            "krewkal.scan.result": str(scan.verdict),
            "krewkal.scan.families": _families(scan.families),
        },
        required=False,
    )
    _alert(daemon, run_id, "post_withheld_on_delivery", **{"krewkal.post.id": attrs["post_id"]})


def _judge_label(post: Mapping[str, Any]) -> str:
    """``none`` without a judge, ``pending`` after a judge error, else the verdict."""
    judged = post.get("judge")
    if not isinstance(judged, Mapping):
        return "none"
    verdict = str(judged.get("verdict", "error"))
    return "pending" if verdict == "error" else verdict


def delivery_view(
    daemon: Daemon, run: Run, reader: str, rid_attrs: tuple[str, dict[str, Any]], now: datetime
) -> tuple[dict[str, Any], QuotedPost]:
    """One post as one reader gets it: the structured item and the quoted element."""
    item_id, attrs = rid_attrs
    post = attrs["post"]
    author = post["author"]
    withheld = post.get("withheld")
    content: dict[str, Any] = {"subject": "", "body": "", "attachments": []}
    label = "pass"
    if withheld is None:
        found = daemon.store.get_content(item_id)
        content = json.loads(found.body) if found is not None else content
        current = _delivery_scan(content)
        if current.withheld is not None:
            _withhold(daemon, run.run_id, item_id, attrs, current)
            withheld = "safety_check"
        else:
            label = current.delivered_label or "pass"
    if withheld is None:
        writer = run.member(author["agent_ref"])
        if writer is not None and writer.status == "revoked":
            withheld = "author_revoked"
    to = post["to"]
    out: dict[str, Any] = {
        "post_id": post["post_id"],
        "kind": post["kind"],
        "from": author["agent_ref"],
        "tool": author["tool"],
        "reported_agent_id": author["reported_agent_id"],
        "to": ["run"] if to == "run" else list(to),
        "thread_id": post["thread_id"],
        "age_s": _age_s(now, post["created_at"]),
        "judge": _judge_label(post),
        "withheld": withheld,
    }
    if withheld is None:
        out.update(scan=label, **content)
    quoted = QuotedPost(
        post_id=post["post_id"],
        kind=post["kind"],
        author_ref=author["agent_ref"],
        tool=author["tool"],
        age_s=out["age_s"],
        to=to_label(to, reader),
        thread_id=post["thread_id"],
        reported_agent_id=author["reported_agent_id"],
        scan="flag" if label == "flag" else "pass",
        judge=out["judge"],
        subject=content["subject"],
        body=content["body"],
        attachments=content["attachments"],
        withheld=withheld,
    )
    return out, quoted


def pushed_ids(daemon: Daemon, run_id: str, reader_key: str) -> frozenset[str]:
    """Post ids already pushed into a reader's context in a run (ADR 0029)."""
    raw = daemon.store.meta_get(f"{PUSHED_PREFIX}{run_id}:{reader_key}")
    try:
        value = json.loads(raw) if raw else []
    except ValueError:
        return frozenset()
    if not isinstance(value, list):
        return frozenset()
    return frozenset(v for v in value if isinstance(v, str))


def mark_delivered(daemon: Daemon, item_id: str, reader: str) -> None:
    """Remember that ``reader`` received this post's text (for copy depth)."""
    with daemon.store.lock:
        found = daemon.store.get_content(item_id)
        if found is None:
            return
        readers = list(found.attrs.get("delivered_to", []))
        if reader not in readers:
            daemon.store.update_content_attrs(
                item_id, {**found.attrs, "delivered_to": [*readers, reader]}
            )


def inbox_read(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``inbox.read``: posts addressed to the caller after its cursor (post.md section 4)."""
    run, member = _active_member(daemon, ctx)
    args = _args(params, _INBOX)
    reader = member.agent_ref
    thread = args.get("thread_id")
    limit = int(args.get("limit", 20))
    saved_key = CURSOR_PREFIX + reader
    if "cursor" in args:
        start = _parse_cursor(args["cursor"])
    elif thread is not None:
        start = 0
    else:
        start = int(daemon.store.meta_get(saved_key) or 0)
    # A post pushed into this member's context counts as read (ADR 0029).
    pushed = (
        pushed_ids(daemon, run.run_id, reader)
        if thread is None and "cursor" not in args
        else frozenset()
    )
    picked: list[tuple[str, dict[str, Any]]] = []
    position = start
    after = start
    more = False
    while not more:
        batch = daemon.store.list_content_meta(
            "post", run_id=run.run_id, after_rid=after, limit=BATCH
        )
        if not batch:
            break
        for meta in batch:
            after = meta.rid
            post = meta.attrs["post"]
            wanted = (
                addressed_to(post["to"], reader, meta.attrs["author"])
                and (thread is None or post["thread_id"] == thread)
                and post["post_id"] not in pushed
            )
            if wanted and len(picked) == limit:
                more = True
                break
            if wanted:
                picked.append((meta.item_id, meta.attrs))
            position = meta.rid
    now = daemon.clock.now()
    items: list[dict[str, Any]] = []
    quoted: list[QuotedPost] = []
    for entry in picked:
        item, element = delivery_view(daemon, run, reader, entry, now)
        _record(
            daemon,
            "post.delivered",
            run_id=run.run_id,
            attrs={
                "krewkal.post.id": item["post_id"],
                "krewkal.post.withheld": item["withheld"],
                "krewkal.post.author": item["from"],
                "krewkal.scan.result": item.get("scan", "withheld"),
                "krewkal.post.channel": "inbox",
            },
            actor=_agent(member),
        )
        if item["withheld"] is None:
            mark_delivered(daemon, entry[0], reader)
        items.append(item)
        quoted.append(element)
    if thread is None and "cursor" not in args:
        daemon.store.meta_set(saved_key, str(position))
    withheld_n = sum(1 for i in items if i["withheld"] is not None)
    _record(
        daemon,
        "inbox.read",
        run_id=run.run_id,
        attrs={
            "krewkal.inbox.delivered": len(items) - withheld_n,
            "krewkal.inbox.withheld": withheld_n,
            "krewkal.inbox.more": more,
            "krewkal.inbox.source": "inbox",
        },
        actor=_agent(member),
        required=False,
    )
    text = render_delivery(quoted) if quoted else render_delivery([]) + "\n\n" + NO_POSTS
    return {"items": items, "next_cursor": _cursor(position), "more": more, "text": text}


# -- lessons ------------------------------------------------------------------------------


def _lesson_fields(lesson: Mapping[str, Any]) -> dict[str, str]:
    fields = lesson_rules.scan_fields(lesson["title"], lesson["sections"])
    for index, path in enumerate(lesson.get("paths", [])):
        fields[f"paths.{index}"] = path
    return fields


def lesson_keep(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``lesson.keep``: store a lesson as ``proposed`` after the safety checks."""
    run, member = _active_member(daemon, ctx)
    lesson = lesson_rules.validate_keep(params.get("lesson"), run.task.task_id)
    scan, cleaned, redactions = check_fields(_lesson_fields(lesson))
    if scan.verdict is Verdict.REJECT:
        _alert(
            daemon,
            run.run_id,
            "scan_rejected",
            **{"krewkal.scan.families": _families(scan.families)},
        )
        raise ApiError(
            "scan_rejected",
            "the safety checks refused this lesson; it was not stored",
            families=_families(scan.families),
        )
    title, sections = lesson_rules.rebuild(cleaned, lesson["sections"])
    paths = [cleaned[f"paths.{i}"] for i in range(len(lesson["paths"]))]
    content = {"title": title, "sections": sections, "paths": paths}
    sha = content_hash(content)
    now = daemon.clock.now()
    lesson_id = new_id("les", now)
    attrs: dict[str, Any] = {
        "status": "proposed",
        "root_sha256": run.workspace_root_sha256,
        "author": member.agent_ref,
        "tool": member.tool,
        "content_sha256": sha,
        "scan": scan.post_scan(),
        "withheld": scan.withheld,
        "approved_by": None,
        "approved_at": None,
    }
    with daemon.store.lock:
        _record(
            daemon,
            "lesson.kept",
            run_id=run.run_id,
            attrs={
                "krewkal.lesson.id": lesson_id,
                "krewkal.content_sha256": sha,
                "krewkal.scan.result": str(scan.verdict),
                "krewkal.scan.families": _families(scan.families),
                "krewkal.scan.secrets_redacted": len(redactions),
            },
            actor=_agent(member),
        )
        daemon.store.put_content(
            lesson_id,
            "lesson",
            json.dumps(content, ensure_ascii=False),
            created_at=iso_ms(now),
            run_id=run.run_id,
            attrs=attrs,
        )
    if scan.verdict is not Verdict.PASS:
        _alert(
            daemon,
            run.run_id,
            f"lesson_{'flagged' if scan.verdict is Verdict.FLAG else 'quarantined'}",
            **{"krewkal.lesson.id": lesson_id, "krewkal.scan.families": _families(scan.families)},
        )
    if redactions:
        _alert(daemon, run.run_id, "secret_redacted", **{"krewkal.lesson.id": lesson_id})
    return {"lesson_id": lesson_id, "status": "proposed", "scan": str(scan.verdict)}


def _approved_lessons(daemon: Daemon, root: str, query: str, limit: int) -> list[Any]:
    store = daemon.store
    if query.strip():
        hits = store.search_content(query, kind="lesson", limit=500)
        return [
            h
            for h in hits
            if h.attrs.get("status") == "approved" and h.attrs.get("root_sha256") == root
        ][:limit]
    metas = store.list_content_meta(
        "lesson",
        newest_first=True,
        limit=limit,
        attr_equals={"status": "approved", "root_sha256": root},
    )
    return [item for m in metas if (item := store.get_content(m.item_id)) is not None]


def lesson_recall(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``lesson.recall``: approved lessons for this workspace, re-checked at delivery."""
    run, member = _active_member(daemon, ctx)
    args = _args(params, _RECALL)
    found = _approved_lessons(
        daemon, run.workspace_root_sha256, str(args.get("query", "")), int(args.get("limit", 5))
    )
    now = daemon.clock.now()
    items: list[dict[str, Any]] = []
    quoted: list[QuotedLesson] = []
    for item in found:
        content = json.loads(item.body)
        current, _cleaned, _ = check_fields(_lesson_fields(content))
        withheld: Withheld | None = None if current.verdict is Verdict.PASS else "safety_check"
        age = _age_s(now, str(item.attrs.get("approved_at") or item.created_at))
        out: dict[str, Any] = {
            "lesson_id": item.item_id,
            "approved_by": str(item.attrs.get("approved_by") or "self"),
            "approved_at": str(item.attrs.get("approved_at") or ""),
            "source_run_id": str(item.run_id),
            "age_s": age,
            "withheld": withheld,
        }
        if withheld is None:
            out.update(title=content["title"], sections=content["sections"], paths=content["paths"])
        items.append(out)
        quoted.append(
            QuotedLesson(
                lesson_id=item.item_id,
                title=content["title"],
                approved_by=out["approved_by"],
                source_run=out["source_run_id"],
                age_s=age,
                sections=content["sections"],
                paths=content["paths"],
                withheld=withheld,
            )
        )
    withheld_n = sum(1 for i in items if i["withheld"] is not None)
    _record(
        daemon,
        "lesson.recalled",
        run_id=run.run_id,
        attrs={
            "krewkal.lesson.ids": [str(i["lesson_id"]) for i in items][:32],
            "krewkal.lesson.count": len(items) - withheld_n,
            "krewkal.lesson.withheld_count": withheld_n,
            "krewkal.lesson.source": "recall",
        },
        actor=_agent(member),
    )
    text = render_lesson_delivery(quoted)
    if not quoted:
        text += "\n\n" + NO_LESSONS
    return {"items": items, "text": text}


def _lesson(daemon: Daemon, params: Mapping[str, Any]) -> tuple[Any, dict[str, Any]]:
    lesson_id = params.get("lesson_id")
    if not isinstance(lesson_id, str) or not lesson_id.startswith("les_"):
        raise ApiError("invalid_params", "lesson_id must be a les_ id", field="lesson_id")
    item = daemon.store.get_content(lesson_id)
    if item is None or item.kind != "lesson":
        raise ApiError("invalid_params", f"no lesson {lesson_id}")
    content: dict[str, Any] = json.loads(item.body)
    if content_hash(content) != item.attrs.get("content_sha256"):
        raise ApiError("internal", "the stored lesson does not match its hash")
    return item, content


def lesson_promote(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``lesson.promote``: presence first; the approval is bound to the content hash."""
    item, content = _lesson(daemon, params)
    if item.attrs.get("status") != "proposed":
        raise ApiError("not_permitted", f"lesson {item.item_id} is {item.attrs.get('status')}")
    sha = str(item.attrs["content_sha256"])
    scan = item.attrs.get("scan", {}).get("result", "pass")
    text = lesson_rules.render_text(content["title"], content["sections"], content["paths"])
    daemon.runs.presence.require(
        action="lesson_promote",
        target=item.item_id,
        summary=(
            f"Promote KrewKal lesson {item.item_id} to every later run in its workspace. "
            f"Safety checks: {scan}. {sha[:23]}. Text: {text}"
        ),
        facts={"lesson_id": item.item_id, "content_sha256": sha},
        client_kind=ctx.client_kind,
        peer_pid=ctx.peer.pid,
        run_id=item.run_id,
    )
    now = iso_ms(daemon.clock.now())
    with daemon.store.lock:
        again = daemon.store.get_content(item.item_id)
        if (
            again is None
            or again.attrs.get("status") != "proposed"
            or again.attrs.get("content_sha256") != sha
        ):
            raise ApiError("invalid_params", "the lesson changed during the prompt")
        _record(
            daemon,
            "lesson.promoted",
            run_id=item.run_id,
            attrs={"krewkal.lesson.id": item.item_id, "krewkal.content_sha256": sha},
            actor=_person(ctx),
        )
        daemon.store.update_content_attrs(
            item.item_id,
            {**again.attrs, "status": "approved", "approved_by": "self", "approved_at": now},
        )
    return {"lesson_id": item.item_id, "status": "approved", "approved_at": now}


def lesson_reject(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``lesson.reject``: refusing (or withdrawing an approval) never needs presence.

    It writes a ``lesson.rejected`` record first, so a withdrawn approval is in the trail.
    """
    item, _content = _lesson(daemon, params)
    with daemon.store.lock:
        _record(
            daemon,
            "lesson.rejected",
            run_id=item.run_id,
            attrs={
                "krewkal.lesson.id": item.item_id,
                "krewkal.content_sha256": str(item.attrs.get("content_sha256", "")),
            },
            actor=_person(ctx),
        )
        daemon.store.update_content_attrs(item.item_id, {**item.attrs, "status": "rejected"})
    return {"lesson_id": item.item_id, "status": "rejected"}


def lesson_list(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``lesson.list``: lessons for the person, with full text, newest first."""
    status = params.get("status")
    if status is not None and status not in ("proposed", "approved", "rejected"):
        raise ApiError("invalid_params", "status must be proposed, approved or rejected")
    lesson_id = params.get("lesson_id")
    if isinstance(lesson_id, str):
        item, _ = _lesson(daemon, params)
        metas = [item]
    else:
        filters = {"status": status} if status else None
        metas = daemon.store.list_content_meta(
            "lesson", newest_first=True, limit=200, attr_equals=filters
        )
    out = []
    for meta in metas:
        item = daemon.store.get_content(meta.item_id)
        if item is None:
            continue
        content = json.loads(item.body)
        out.append(
            {
                "lesson_id": item.item_id,
                "status": item.attrs.get("status"),
                "source_run_id": item.run_id,
                "author": item.attrs.get("author"),
                "created_at": item.created_at,
                "content_sha256": item.attrs.get("content_sha256"),
                "scan": item.attrs.get("scan"),
                "approved_by": item.attrs.get("approved_by"),
                "approved_at": item.attrs.get("approved_at"),
                "title": content["title"],
                "sections": content["sections"],
                "paths": content["paths"],
                "text": lesson_rules.render_text(
                    content["title"], content["sections"], content["paths"]
                ),
            }
        )
    return {"items": out}


# -- board for the person -----------------------------------------------------------------


def board_read(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``board.read``: every post of a run as the person sees it, withheld ones marked.

    Withheld posts show their reason and scan families; their text is included only
    with ``include_withheld_text``. Nothing here changes a post or writes a delivery.
    """
    run_id = params.get("run_id")
    if not isinstance(run_id, str):
        workspace = params.get("workspace")
        if not isinstance(workspace, str):
            raise ApiError("invalid_params", "run_id or workspace is required")
        run_id = daemon.runs.run_for_workspace(workspace).run_id
    run = daemon.runs.get(run_id)
    after = _parse_cursor(params["after"]) if "after" in params else 0
    raw_limit = params.get("limit", 200)
    limit = raw_limit if isinstance(raw_limit, int) and 0 < raw_limit <= 500 else 200
    thread = params.get("thread_id")
    show_withheld = params.get("include_withheld_text") is True
    now = daemon.clock.now()
    items = []
    position = after
    for meta in daemon.store.list_content_meta(
        "post", run_id=run.run_id, after_rid=after, limit=limit
    ):
        position = meta.rid
        post = dict(meta.attrs["post"])
        if thread is not None and post["thread_id"] != thread:
            continue
        found = daemon.store.get_content(meta.item_id)
        content = json.loads(found.body) if found is not None else {}
        withheld = post.get("withheld")
        if withheld is None and content and _delivery_scan(content).withheld:
            withheld = "safety_check"
        entry = {
            **post,
            "withheld": withheld,
            "age_s": _age_s(now, post["created_at"]),
            "copy_of": meta.attrs.get("copy_of"),
            "copy_depth": meta.attrs.get("copy_depth", 0),
        }
        if withheld is None or show_withheld:
            entry.update(content)
        items.append(entry)
    return {"run_id": run.run_id, "items": items, "next_cursor": _cursor(position)}


BOARD_HANDLERS: Mapping[str, Handler] = {
    "post.create": post_create,
    "inbox.read": inbox_read,
    "lesson.keep": lesson_keep,
    "lesson.recall": lesson_recall,
    "lesson.promote": lesson_promote,
    "lesson.reject": lesson_reject,
    "lesson.list": lesson_list,
    "board.read": board_read,
}
