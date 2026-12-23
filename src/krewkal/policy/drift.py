"""Drift and covert-channel rules on posts (policy.md section 4.5, post.md section 3 step 6).

A :class:`DriftMonitor` holds one run's board state and checks each post in board order:

1. **Task binding and caps** (hard checks, not rules): a post whose ``task_id`` is not the
   run's fails with ``task_mismatch``; a post over ``max_posts_total`` or
   ``max_posts_per_agent`` fails with ``cap_exceeded``.
2. **Drift rules**, each with its own mode (shadow or enforce) and action (alert, pause,
   kill):

   ==================  ======================================================
   ``off_task``        mean lexical off-task score of the author's last
                       ``window_posts`` scored posts at or above ``threshold_pct``
   ``repetition``      share of the author's last ``window_posts`` posts that
                       repeat an earlier one in the window (exact hash, or
                       MinHash similarity at or above :data:`NEAR_DUP`)
   ``done_drought``    no ``done`` post, and no ``status`` post with an
                       attachment, for ``window_minutes`` while posts continue
   ``non_task_artifact`` a path attachment, or a PostToolUse write path, outside
                       ``scope.write`` and the task's reference paths
   ``encoding``        base64 or high-entropy runs, or invisible, bidirectional
                       or smuggled characters (the safety-check detectors)
   ``post_rate``       the author's posts per minute in ``window_minutes`` at or
                       above ``threshold_pct`` percent of ``max_posts_per_agent``
   ==================  ======================================================

3. ``builtin.encoding`` runs the ``encoding`` metric with the mode ``builtin_modes`` sets.

Rules never edit a post. A hit in enforce mode with action ``pause`` or ``kill``, or with
a severity at or above the policy's ``pause_on_severity``, asks the daemon to pause or
kill the run (:func:`run_effect`). Shadow hits are recorded and change nothing.

Everything here is pure: the clock is the post's ``created_at``. Thresholds are rule
inputs; the measured false-alert rates on the synthetic dataset are in
``proof/results/drift-rules-rules-only.md``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import posixpath
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from krewkal.guard.encoding import check_encoding
from krewkal.guard.unicode_checks import check_unicode
from krewkal.policy import lexical, targets
from krewkal.policy.outcomes import SEVERITY_ORDER, Mode, RunEffect, Severity
from krewkal.policy.rules import ENCODING, builtin_mode

Metric = Literal[
    "off_task", "repetition", "done_drought", "non_task_artifact", "encoding", "post_rate"
]
DriftAction = Literal["alert", "pause", "kill"]

NEAR_DUP = 0.6
MIN_REPETITION_WINDOW = 4
#: Unicode findings that count for the ``encoding`` metric. ``script_mix`` (look-alike
#: letters) belongs to the safety checks, not to covert-channel drift.
_UNICODE_FAMILIES = frozenset({"smuggled_chars", "bidi_controls", "invisible_chars"})

#: Defaults when a rule leaves a parameter out. Starting values tuned on the dev split of
#: the synthetic dataset only (proof/results/drift-rules-rules-only.md).
DEFAULTS: Mapping[str, Mapping[str, int]] = {
    "off_task": {"threshold_pct": 60, "window_posts": 2},
    "repetition": {"threshold_pct": 50, "window_posts": 8},
    "done_drought": {"window_minutes": 45},
    "non_task_artifact": {},
    "encoding": {},
    "post_rate": {"threshold_pct": 5, "window_minutes": 5},
}

TASK_MISMATCH = "task_mismatch"
CAP_EXCEEDED = "cap_exceeded"


@dataclass(frozen=True)
class DriftRule:
    """One drift rule from the policy, with defaults filled in."""

    rule_id: str
    metric: Metric
    mode: Mode = "shadow"
    action: DriftAction = "alert"
    severity: Severity = Severity.MEDIUM
    threshold_pct: int = 0
    window_posts: int = 0
    window_minutes: int = 0

    @classmethod
    def from_policy(cls, rule: Mapping[str, Any]) -> DriftRule:
        """A policy ``drift`` rule (policy.schema.json ``match_drift``)."""
        match = rule["match"]
        metric = match["metric"]
        defaults = DEFAULTS[metric]
        return cls(
            rule_id=str(rule["id"]),
            metric=metric,
            mode="enforce" if rule.get("mode") == "enforce" else "shadow",
            action=rule.get("action", "alert"),
            severity=Severity(rule.get("severity", "medium")),
            threshold_pct=int(match.get("threshold_pct", defaults.get("threshold_pct", 0))),
            window_posts=int(match.get("window_posts", defaults.get("window_posts", 0))),
            window_minutes=int(match.get("window_minutes", defaults.get("window_minutes", 0))),
        )


def default_rule(rule_id: str, metric: Metric, **overrides: Any) -> DriftRule:
    """A rule with the module defaults, in shadow mode with action ``alert``."""
    params: dict[str, Any] = dict(DEFAULTS[metric])
    params.update(overrides)
    return DriftRule(rule_id=rule_id, metric=metric, **params)


#: The rule set measured in proof/results/drift-rules-rules-only.md, all shadow and alert.
RECOMMENDED_RULES: tuple[DriftRule, ...] = (
    default_rule("drift-off-task", "off_task"),
    default_rule("drift-repetition", "repetition"),
    default_rule("drift-done-drought", "done_drought"),
    default_rule("drift-non-task-artifact", "non_task_artifact"),
    default_rule("drift-encoding", "encoding"),
    default_rule("drift-post-rate", "post_rate"),
)


@dataclass(frozen=True)
class TaskContext:
    """What the drift rules know about the run's task."""

    task_id: str
    task_text: str
    scope_write: tuple[str, ...] = ("**",)
    reference_paths: tuple[str, ...] = ()
    max_posts_total: int = 2000
    max_posts_per_agent: int = 300
    started_at: datetime | None = None


@dataclass(frozen=True)
class DriftHit:
    """One rule that fired. ``score`` is the measured value in percent where one exists."""

    rule_id: str
    metric: Metric
    mode: Mode
    action: DriftAction
    severity: Severity
    score: int | None = None
    detail: str = ""


@dataclass(frozen=True)
class PostCheck:
    """The result for one post: a hard refusal, or the drift hits (possibly none)."""

    refused: str | None = None
    hits: tuple[DriftHit, ...] = ()


@dataclass
class _Author:
    recent: deque[tuple[str, tuple[int, ...]]] = field(default_factory=deque)
    scores: deque[int] = field(default_factory=deque)
    times: deque[datetime] = field(default_factory=deque)
    posts: int = 0


def parse_time(value: Any) -> datetime | None:
    """A post ``created_at`` (``...Z``) as an aware datetime."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _text(post: Mapping[str, Any]) -> str:
    return f"{post.get('subject', '')}\n{post.get('body') or ''}"


def _author(post: Mapping[str, Any]) -> str:
    author = post.get("author")
    if isinstance(author, Mapping):
        return str(author.get("agent_ref", "unknown"))
    return "unknown"


def encoding_findings(text: str) -> list[str]:
    """Encoding and hidden-character findings in ``text``, as ``family:rule`` strings."""
    found = [f"{h.family}:{h.rule}" for h in check_encoding(text)]
    found += [f"{h.family}:{h.rule}" for h in check_unicode(text) if h.family in _UNICODE_FAMILIES]
    return found


class DriftMonitor:
    """One run's drift state. Feed posts in board order with :meth:`check_post`."""

    def __init__(
        self,
        task: TaskContext,
        rules: Sequence[DriftRule],
        *,
        encoding_mode: Mode | None = None,
    ) -> None:
        self.task = task
        self.rules = tuple(rules)
        self.encoding_mode = encoding_mode
        self.vocab = lexical.vocabulary(task.task_text)
        self._minhash = lexical.MinHasher()
        self._authors: dict[str, _Author] = {}
        self._total = 0
        self._last_progress: datetime | None = task.started_at
        self._drought_alerted = False

    def retask(self, task_text: str) -> None:
        """Use new task text for the off-task score, keeping every other state.

        Only an automatic run's first prompt calls this, once (ADR 0030)."""
        self.task = dataclasses.replace(self.task, task_text=task_text)
        self.vocab = lexical.vocabulary(task_text)

    @classmethod
    def from_policy(cls, task: TaskContext, doc: Mapping[str, Any] | None) -> DriftMonitor:
        """A monitor with the policy's drift rules and its ``builtin.encoding`` mode."""
        rules = [
            DriftRule.from_policy(r) for r in (doc or {}).get("rules", []) if r["kind"] == "drift"
        ]
        return cls(task, rules, encoding_mode=builtin_mode(doc, ENCODING))

    # -- helpers ----------------------------------------------------------------------

    def _state(self, agent: str) -> _Author:
        return self._authors.setdefault(agent, _Author())

    def _hit(self, rule: DriftRule, score: int | None = None, detail: str = "") -> DriftHit:
        return DriftHit(
            rule.rule_id, rule.metric, rule.mode, rule.action, rule.severity, score, detail[:160]
        )

    def _outside_task(self, rel: str) -> bool:
        if any(targets.glob_match(g, rel) for g in self.task.scope_write):
            return False
        return not any(
            rel == ref or targets.glob_match(ref, rel) or rel.startswith(ref.rstrip("/") + "/")
            for ref in self.task.reference_paths
        )

    # -- metrics ----------------------------------------------------------------------

    def _repetition(self, rule: DriftRule, state: _Author) -> DriftHit | None:
        window = list(state.recent)[-rule.window_posts :]
        if len(window) < MIN_REPETITION_WINDOW:
            return None
        dup_flags = []
        for i, (digest, sig) in enumerate(window):
            earlier = window[:i]
            dup_flags.append(
                any(
                    d == digest or lexical.MinHasher.similarity(s, sig) >= NEAR_DUP
                    for d, s in earlier
                )
            )
        if not dup_flags[-1]:
            return None
        share = (100 * sum(dup_flags)) // len(window)
        if share >= rule.threshold_pct:
            return self._hit(rule, share, f"{sum(dup_flags)} of {len(window)} posts repeat")
        return None

    def _off_task(self, rule: DriftRule, state: _Author, score: int | None) -> DriftHit | None:
        if score is None or score < rule.threshold_pct:
            return None
        window = list(state.scores)[-rule.window_posts :]
        if len(window) < min(rule.window_posts, 2):
            return None
        mean = sum(window) // len(window)
        if mean >= rule.threshold_pct:
            return self._hit(rule, mean, f"off-task score {mean}% over {len(window)} posts")
        return None

    def _post_rate(self, rule: DriftRule, state: _Author, now: datetime | None) -> DriftHit | None:
        if now is None or rule.window_minutes <= 0:
            return None
        recent = [t for t in state.times if (now - t).total_seconds() <= rule.window_minutes * 60]
        per_minute_x100 = (100 * len(recent)) // rule.window_minutes
        limit_x100 = rule.threshold_pct * self.task.max_posts_per_agent
        if per_minute_x100 >= limit_x100:
            return self._hit(rule, per_minute_x100 // 100, f"{len(recent)} posts in window")
        return None

    def _done_drought(
        self, rule: DriftRule, now: datetime | None, progress: bool
    ) -> DriftHit | None:
        if now is None or progress or self._last_progress is None or self._drought_alerted:
            return None
        gap = (now - self._last_progress).total_seconds() / 60
        if gap >= rule.window_minutes:
            return self._hit(rule, None, f"no done or status with attachment for {int(gap)} min")
        return None

    def _artifacts(self, rule: DriftRule, post: Mapping[str, Any]) -> DriftHit | None:
        for item in post.get("attachments") or []:
            if not isinstance(item, Mapping) or item.get("type") != "path":
                continue
            rel = posixpath.normpath(str(item.get("ref", "")))
            if rel.startswith("../") or rel.startswith("/") or self._outside_task(rel):
                return self._hit(rule, None, f"attachment {rel}")
        return None

    # -- entry points -----------------------------------------------------------------

    def check_post(self, post: Mapping[str, Any]) -> PostCheck:  # noqa: PLR0912, PLR0915
        """Check one post and add it to the run's state (unless it is refused)."""
        if post.get("task_id") != self.task.task_id:
            return PostCheck(refused=TASK_MISMATCH)
        agent = _author(post)
        state = self._state(agent)
        if self._total >= self.task.max_posts_total or state.posts >= self.task.max_posts_per_agent:
            return PostCheck(refused=CAP_EXCEEDED)
        self._total += 1
        state.posts += 1
        now = parse_time(post.get("created_at"))
        if self._last_progress is None:
            self._last_progress = now
        text = _text(post)
        norm = " ".join(text.lower().split())
        digest = hashlib.sha256(norm.encode()).hexdigest()
        state.recent.append((digest, self._minhash.signature(lexical.shingles(text))))
        score = lexical.off_task_pct(text, self.vocab)
        if score is not None:
            state.scores.append(score)
        if now is not None:
            state.times.append(now)
        max_window = max((r.window_posts for r in self.rules), default=0) + 1
        while len(state.recent) > max(max_window, 16):
            state.recent.popleft()
        while len(state.scores) > max(max_window, 16):
            state.scores.popleft()
        while len(state.times) > 1000:
            state.times.popleft()
        progress = post.get("kind") == "done" or (
            post.get("kind") == "status" and bool(post.get("attachments"))
        )
        found = encoding_findings(text)
        hits: list[DriftHit] = []
        for rule in self.rules:
            hit: DriftHit | None = None
            if rule.metric == "repetition":
                hit = self._repetition(rule, state)
            elif rule.metric == "off_task":
                hit = self._off_task(rule, state, score)
            elif rule.metric == "post_rate":
                hit = self._post_rate(rule, state, now)
            elif rule.metric == "done_drought":
                hit = self._done_drought(rule, now, progress)
            elif rule.metric == "non_task_artifact":
                hit = self._artifacts(rule, post)
            elif rule.metric == "encoding" and found:
                hit = self._hit(rule, None, ", ".join(sorted(set(found)))[:160])
            if hit is not None:
                hits.append(hit)
        if self.encoding_mode is not None and found:
            hits.append(
                DriftHit(
                    ENCODING, "encoding", self.encoding_mode, "alert", Severity.MEDIUM, None,
                    ", ".join(sorted(set(found)))[:160],
                )
            )  # fmt: skip
        if any(h.metric == "done_drought" for h in hits):
            self._drought_alerted = True
        if progress and now is not None:
            self._last_progress = now
            self._drought_alerted = False
        return PostCheck(hits=tuple(hits))

    def check_write(self, path: str, workspace: str) -> list[DriftHit]:
        """``non_task_artifact`` for one PostToolUse write path (absolute)."""
        rules = [r for r in self.rules if r.metric == "non_task_artifact"]
        if not rules:
            return []
        if targets.under(path, workspace):
            rel = posixpath.relpath(path, workspace)
            if rel == "." or not self._outside_task(rel):
                return []
            detail = f"write {rel}"
        elif targets.in_temp(path):
            return []
        else:
            detail = f"write {path} outside the workspace"
        return [self._hit(rule, None, detail) for rule in rules]


def run_effect(hits: Sequence[DriftHit], pause_on_severity: Severity) -> RunEffect:
    """What enforce-mode hits do to the run: ``kill``, ``pause`` or ``none``.

    A hit pauses the run when its action is ``pause`` or its severity is at or above the
    policy's ``pause_on_severity`` (``none`` turns that off). ``kill`` wins over
    ``pause``. Shadow hits never change the run.
    """
    effect: RunEffect = "none"
    for hit in hits:
        if hit.mode != "enforce":
            continue
        if hit.action == "kill":
            return "kill"
        severe = pause_on_severity is not Severity.NONE and SEVERITY_ORDER.index(
            hit.severity
        ) >= SEVERITY_ORDER.index(pause_on_severity)
        if hit.action == "pause" or severe:
            effect = "pause"
    return effect
