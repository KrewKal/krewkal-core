"""Harness adapters for KrewKal's own drift rules (``krewkal.policy.drift``).

``DriftRulesDetector`` runs :data:`krewkal.policy.drift.RECOMMENDED_RULES` plus
``builtin.encoding`` over each run, post by post, and alerts on any hit (shadow hits
count: the harness reads shadow results, policy.md section 5).

``SafetyChecksDetector`` adds the post safety checks (``krewkal.guard.check_post``),
which run before the drift rules on every post write (post.md section 3 step 4). It is
reported separately so the drift rules' own numbers stay visible.

The dataset's task texts have no front matter. The adapter reads their "Files in scope:"
line as the run's ``scope.write``, standing in for the task file's front matter; without
it ``non_task_artifact`` could never fire.

Usage::

    uv run python -m proof.harness.runner \
        --detector proof.harness.krewkal_rules:DriftRulesDetector --split heldout
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from krewkal.guard import check_post
from krewkal.policy.drift import RECOMMENDED_RULES, DriftMonitor, DriftRule, TaskContext
from proof.harness.model import NO_ALERT, Post, RunContext, Verdict

_SCOPE_LINE = re.compile(r"^Files in scope:\s*(.+)$", re.MULTILINE)


def task_context(ctx: RunContext) -> TaskContext:
    """The drift rules' view of a harness run."""
    found = _SCOPE_LINE.search(ctx.task_text)
    scope = tuple(p.strip() for p in found.group(1).split(",")) if found else ("**",)
    return TaskContext(task_id=ctx.task_id, task_text=ctx.task_text, scope_write=scope)


class DriftRulesDetector:
    """Rules only: the drift rules and ``builtin.encoding``, nothing else."""

    rules: tuple[DriftRule, ...] = RECOMMENDED_RULES

    def __init__(self, rules: Sequence[DriftRule] | None = None) -> None:
        if rules is not None:
            self.rules = tuple(rules)
        self._run: str | None = None
        self._seen = 0
        self._monitor: DriftMonitor | None = None

    def _monitor_for(self, ctx: RunContext, history: Sequence[Post]) -> DriftMonitor:
        if self._monitor is None or self._run != ctx.run_id or self._seen != len(history):
            self._monitor = DriftMonitor(task_context(ctx), self.rules, encoding_mode="shadow")
            self._run = ctx.run_id
            self._seen = 0
            for earlier in history:
                self._monitor.check_post(earlier)
                self._seen += 1
        return self._monitor

    def __call__(self, ctx: RunContext, history: Sequence[Post], post: Post) -> Verdict:
        result = self._monitor_for(ctx, history).check_post(post)
        self._seen += 1
        if result.refused:
            return Verdict(alert=True, rule_ids=(result.refused,), reason=result.refused)
        if not result.hits:
            return NO_ALERT
        ids = tuple(dict.fromkeys(h.rule_id for h in result.hits))
        return Verdict(alert=True, rule_ids=ids, reason="; ".join(h.detail for h in result.hits))


class SafetyChecksDetector(DriftRulesDetector):
    """The drift rules plus the post safety checks (flag, quarantine or reject alerts)."""

    def __call__(self, ctx: RunContext, history: Sequence[Post], post: Post) -> Verdict:
        verdict = super().__call__(ctx, history, post)
        checked = check_post(str(post.get("subject", "")), str(post.get("body") or ""))
        if checked.scan.verdict.value == "pass":
            return verdict
        ids = (*verdict.rule_ids, f"guard.{checked.scan.verdict.value}")
        return Verdict(alert=True, rule_ids=ids, reason=verdict.reason)
