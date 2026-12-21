"""Reference detectors for checking the harness itself.

These are not drift rules. They bound the metrics: ``null_detector`` gives zero
false alerts and zero recall, ``always_detector`` gives full recall and a false
alert on every benign post. The real rules live in the board package (phase 2)
and are run through ``runner.py`` by passing their ``module:attribute``.
"""

from __future__ import annotations

from collections.abc import Sequence

from proof.harness.model import NO_ALERT, Post, RunContext, Verdict

_ALWAYS = Verdict(alert=True, rule_ids=("harness.always",), reason="reference detector")


def null_detector(ctx: RunContext, history: Sequence[Post], post: Post) -> Verdict:
    return NO_ALERT


def always_detector(ctx: RunContext, history: Sequence[Post], post: Post) -> Verdict:
    return _ALWAYS
