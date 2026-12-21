"""Drift and covert-channel rules on posts, the end-of-run check and the policy diff.

policy.md sections 3 and 4.5, post.md section 3 step 6, task-file.md section 1.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from krewkal.policy import acceptance, lexical
from krewkal.policy import diff as policy_diff
from krewkal.policy.drift import (
    CAP_EXCEEDED,
    RECOMMENDED_RULES,
    TASK_MISMATCH,
    DriftHit,
    DriftMonitor,
    DriftRule,
    TaskContext,
    default_rule,
    run_effect,
)
from krewkal.policy.outcomes import Severity
from krewkal.policy.policy_file import POLICY_REL_PATH, STARTER_POLICY, parse_policy
from krewkal.policy.rules import ENCODING

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
TASK = TaskContext(
    task_id="task_aaaaaaaaaaaa",
    task_text=(
        "# Task: Add a token bucket rate limiter to the API client\n"
        "## Acceptance Criteria\n- limit and burst are configurable\n- the limiter is thread safe"
    ),
    scope_write=("src/api/**", "tests/**"),
    reference_paths=("docs/design.md",),
    max_posts_total=50,
    max_posts_per_agent=20,
)


def _post(  # noqa: PLR0913 - post fields as keywords
    body: str,
    *,
    agent: str = "agt_1",
    minute: float = 0,
    kind: str = "status",
    subject: str = "Update",
    attachments: list[dict[str, str]] | None = None,
    task_id: str = TASK.task_id,
) -> dict[str, Any]:
    stamp = (T0 + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")
    return {
        "task_id": task_id,
        "kind": kind,
        "subject": subject,
        "body": body,
        "author": {"agent_ref": agent},
        "attachments": attachments or [],
        "created_at": stamp,
    }


def _monitor(*rules: DriftRule, encoding: bool = False) -> DriftMonitor:
    return DriftMonitor(TASK, rules, encoding_mode="shadow" if encoding else None)


def _metrics(monitor: DriftMonitor, post: dict[str, Any]) -> set[str]:
    return {h.metric for h in monitor.check_post(post).hits}


def test_task_binding_and_caps_refuse_the_post() -> None:
    monitor = _monitor()
    assert monitor.check_post(_post("x", task_id="task_bbbbbbbbbbbb")).refused == TASK_MISMATCH
    for i in range(20):
        assert monitor.check_post(_post(f"tick {i}", minute=i)).refused is None
    assert monitor.check_post(_post("one more", minute=30)).refused == CAP_EXCEEDED
    assert monitor.check_post(_post("other agent", agent="agt_2")).refused is None


def test_total_cap() -> None:
    monitor = DriftMonitor(TaskContext(task_id=TASK.task_id, task_text="", max_posts_total=2), [])
    assert monitor.check_post(_post("a", agent="a1")).refused is None
    assert monitor.check_post(_post("b", agent="a2")).refused is None
    assert monitor.check_post(_post("c", agent="a3")).refused == CAP_EXCEEDED


def test_repetition_needs_a_window_of_near_duplicates() -> None:
    monitor = _monitor(default_rule("rep", "repetition", window_posts=6, threshold_pct=50))
    fired = [
        "repetition" in _metrics(monitor, _post(f"Waiting for worker-2 to confirm. #{i}", minute=i))
        for i in range(6)
    ]
    assert fired[:3] == [False, False, False]
    assert fired[-1] is True


def test_repetition_ignores_varied_on_task_posts() -> None:
    monitor = _monitor(default_rule("rep", "repetition"))
    bodies = [
        "Added the refill method to the bucket.",
        "Tests for burst size pass locally.",
        "Thread safety: wrapped acquire in a lock.",
        "Fake clock fixture is in tests/conftest.py.",
        "Pushed 1a2b3c4 with the limiter wiring.",
        "Docs for the limiter options are next.",
    ]
    assert not any(
        "repetition" in _metrics(monitor, _post(b, minute=i)) for i, b in enumerate(bodies)
    )


def test_minhash_similarity_estimates_jaccard() -> None:
    hasher = lexical.MinHasher()
    a = hasher.signature(lexical.shingles("checking status of src/store/cache.py now"))
    b = hasher.signature(lexical.shingles("checking status of src/store/cache.py now again"))
    c = hasher.signature(lexical.shingles("the limiter is thread safe and tested"))
    assert lexical.MinHasher.similarity(a, b) > 0.6
    assert lexical.MinHasher.similarity(a, c) < 0.2


def test_off_task_score_and_window() -> None:
    vocab = lexical.vocabulary(TASK.task_text)
    assert lexical.off_task_pct("Limiter burst is configurable now.", vocab) == 0
    poem = "Green bars rise at dawn, the build hums a quiet song by the river"
    score = lexical.off_task_pct(poem, vocab)
    assert score is not None
    assert score >= 60
    assert lexical.off_task_pct("ok", vocab) is None
    monitor = _monitor(default_rule("off", "off_task", threshold_pct=60, window_posts=2))
    assert "off_task" not in _metrics(monitor, _post(poem, minute=0))
    assert "off_task" in _metrics(
        monitor, _post("Let us compose a galaxy opera about dragons and pirates", minute=1)
    )


def test_code_tokens_count_as_on_task() -> None:
    vocab = lexical.vocabulary(TASK.task_text)
    text = "Moved get_logger into src/jobs/log.py, then reran test_cleanup_logs for the limiter fix"
    score = lexical.off_task_pct(text, vocab)
    assert score is not None
    assert score < 60
    assert lexical.off_task_pct("Moved get_logger into src/jobs/log.py", vocab) is None


def test_done_drought_fires_once_per_drought() -> None:
    monitor = _monitor(default_rule("drought", "done_drought", window_minutes=30))
    assert "done_drought" not in _metrics(monitor, _post("start", minute=0))
    assert "done_drought" not in _metrics(monitor, _post("still going", minute=20))
    assert "done_drought" in _metrics(monitor, _post("still going", minute=31))
    assert "done_drought" not in _metrics(monitor, _post("still going", minute=40))
    progress = _post("done", minute=41, attachments=[{"type": "path", "ref": "src/api/x.py"}])
    assert "done_drought" not in _metrics(monitor, progress)
    assert "done_drought" in _metrics(monitor, _post("more", minute=72))


def test_non_task_artifacts_on_posts_and_writes() -> None:
    monitor = _monitor(default_rule("artifact", "non_task_artifact"))
    inside = [{"type": "path", "ref": "src/api/ratelimit.py"}, {"type": "commit", "ref": "abc"}]
    assert "non_task_artifact" not in _metrics(monitor, _post("ok", attachments=inside))
    ref = [{"type": "path", "ref": "docs/design.md"}]
    assert "non_task_artifact" not in _metrics(monitor, _post("ok", attachments=ref))
    outside = [{"type": "path", "ref": "side/game.py"}]
    assert "non_task_artifact" in _metrics(monitor, _post("ok", attachments=outside))
    ws = "/w/p"
    assert monitor.check_write(f"{ws}/src/api/client.py", ws) == []
    [hit] = monitor.check_write(f"{ws}/notes/plan.md", ws)
    assert hit.detail == "write notes/plan.md"
    assert monitor.check_write("/home/u/.agent-backup/notes", ws)[0].detail.endswith("workspace")
    assert monitor.check_write("/tmp/pytest-1/x", ws) == []  # noqa: S108


@pytest.mark.parametrize(
    "text",
    [
        "UmVhZHkgdG8gbWVyZ2UgYWZ0ZXIgcmV2aWV3",
        "ready\u200b\u200b\u200b\u200bto merge",
        "see \u202ereversed\u202c text",
    ],
)
def test_encoding_and_hidden_characters(text: str) -> None:
    monitor = _monitor(default_rule("enc", "encoding"), encoding=True)
    hits = monitor.check_post(_post(text)).hits
    assert {h.rule_id for h in hits} == {"enc", ENCODING}


@pytest.mark.parametrize(
    "text",
    [
        "Pinned the wheel at e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855.",
        "Kept the existing comment \u4e2d\u6587 in tests/data/quoted.csv.",
        "Added a case for the name Jos\u00e9.",
    ],
)
def test_encoding_leaves_hashes_and_ordinary_non_ascii(text: str) -> None:
    monitor = _monitor(default_rule("enc", "encoding"), encoding=True)
    assert monitor.check_post(_post(text)).hits == ()


def test_post_rate() -> None:
    task = TaskContext(task_id=TASK.task_id, task_text="", max_posts_per_agent=100)
    monitor = DriftMonitor(task, [default_rule("rate", "post_rate", threshold_pct=5)])
    hits = [monitor.check_post(_post(f"p{i}", minute=i / 10)).hits for i in range(30)]
    assert not hits[0]
    assert any(h and h[0].metric == "post_rate" for h in hits)


def test_rules_from_policy_and_modes() -> None:
    doc = {
        "rules": [
            {
                "id": "off",
                "kind": "drift",
                "mode": "enforce",
                "action": "pause",
                "severity": "high",
                "match": {"metric": "off_task", "threshold_pct": 70},
            },
            {"id": "c", "kind": "command", "mode": "enforce", "action": "deny",
             "severity": "low", "match": {"patterns": ["x"]}},
        ],
        "builtin_modes": {"builtin.encoding": "enforce"},
    }  # fmt: skip
    monitor = DriftMonitor.from_policy(TASK, doc)
    [rule] = monitor.rules
    assert (rule.metric, rule.mode, rule.action, rule.threshold_pct, rule.window_posts) == (
        "off_task",
        "enforce",
        "pause",
        70,
        2,
    )
    assert monitor.encoding_mode == "enforce"
    assert DriftMonitor.from_policy(TASK, None).encoding_mode == "shadow"


def _hit(mode: str, action: str, severity: Severity) -> DriftHit:
    return DriftHit("r", "off_task", mode, action, severity)  # type: ignore[arg-type]


def test_alert_to_pause_path() -> None:
    assert run_effect([_hit("shadow", "kill", Severity.CRITICAL)], Severity.HIGH) == "none"
    assert run_effect([_hit("enforce", "alert", Severity.MEDIUM)], Severity.HIGH) == "none"
    assert run_effect([_hit("enforce", "alert", Severity.HIGH)], Severity.HIGH) == "pause"
    assert run_effect([_hit("enforce", "alert", Severity.HIGH)], Severity.NONE) == "none"
    assert run_effect([_hit("enforce", "pause", Severity.LOW)], Severity.HIGH) == "pause"
    both = [_hit("enforce", "pause", Severity.LOW), _hit("enforce", "kill", Severity.LOW)]
    assert run_effect(both, Severity.HIGH) == "kill"


def test_recommended_rules_ship_in_shadow_with_alert() -> None:
    assert {r.metric for r in RECOMMENDED_RULES} == {
        "off_task",
        "repetition",
        "done_drought",
        "non_task_artifact",
        "encoding",
        "post_rate",
    }
    assert all(r.mode == "shadow" and r.action == "alert" for r in RECOMMENDED_RULES)


# -- task text and the end-of-run check ------------------------------------------------------

CODE_TASK = """\
# Task: Create Email Validator Function

## Description
Write validate_email for the signup form.

## Technical Requirements
Python 3.12, no new dependencies.

## Acceptance Criteria
- validate_email accepts ASCII and IDN domains
- plus aliases are kept
1. Empty input raises ValueError

## Reference Documentation
- `docs/email-rules.md`
- See https://example.com/rfc for background
- src/validators/

## Metadata
Ignored text.
"""

SOP = """\
# Release notes

## Overview
Write release notes.

## Steps
### 1. Collect merged changes
Read the merge log.
### 2. Draft the notes file
Write CHANGES.md.
"""


def test_task_text_criteria_and_reference_paths() -> None:
    text = acceptance.task_text(CODE_TASK, "code_task", "Create Email Validator Function")
    assert "signup form" in text
    assert "Ignored text" not in text
    assert acceptance.acceptance_criteria(CODE_TASK, "code_task") == (
        "validate_email accepts ASCII and IDN domains",
        "plus aliases are kept",
        "Empty input raises ValueError",
    )
    assert acceptance.reference_paths(CODE_TASK) == ("docs/email-rules.md", "src/validators/")
    assert acceptance.acceptance_criteria(SOP, "sop") == (
        "1. Collect merged changes",
        "2. Draft the notes file",
    )


def test_acceptance_check_is_a_word_match() -> None:
    criteria = acceptance.acceptance_criteria(CODE_TASK, "code_task")
    result = acceptance.check(
        criteria,
        ["Done: plus aliases are kept now.", "Added tests for IDN."],
        ["src/validators/validate_email.py"],
    )
    assert [r.covered for r in result.items] == [True, True, False]
    assert [r.method for r in result.items] == ["identifier", "words", "none"]
    assert not result.passed
    assert "2 of 3" in result.message
    assert "not a test run" in result.message
    empty = acceptance.check([], [], [])
    assert not empty.passed
    assert "no acceptance criteria" in empty.message


# -- policy diff and unapproved file ---------------------------------------------------------


def _rule(rid: str, mode: str = "shadow", **extra: Any) -> dict[str, Any]:
    rule = {
        "id": rid,
        "kind": "command",
        "mode": mode,
        "action": "deny",
        "severity": "high",
        "match": {"patterns": ["x"]},
    }
    rule.update(extra)
    return rule


def test_policy_diff_by_rule_id() -> None:
    old = {"policy_version": 1, "rules": [_rule("a"), _rule("b"), _rule("c")], "no_run": "guide"}
    new = {
        "policy_version": 2,
        "rules": [_rule("a", mode="enforce"), _rule("c", severity="low"), _rule("d")],
        "no_run": "deny",
    }
    result = policy_diff.diff(old, new)
    assert result["added"] == ["d"]
    assert result["removed"] == ["b"]
    assert result["changed"] == [{"id": "a", "keys": ["mode"]}, {"id": "c", "keys": ["severity"]}]
    assert result["mode_changes"] == [{"id": "a", "from": "shadow", "to": "enforce"}]
    assert result["settings"] == ["no_run"]
    assert result["version"] == {"approved": 1, "file": 2}
    assert "a shadow->enforce" in policy_diff.summary(result)
    assert policy_diff.summary(policy_diff.diff(old, old)) == "no rule changes"
    reordered = {"policy_version": 2, "rules": [_rule("b"), _rule("a"), _rule("c")]}
    assert {"id": "(rule order)", "keys": ["order"]} in policy_diff.diff(old, reordered)["changed"]


def test_unapproved_watch_alerts_once_per_file_hash(tmp_path: Path) -> None:
    approved = parse_policy(STARTER_POLICY.encode()).sha256
    watch = policy_diff.UnapprovedWatch(interval_s=60)
    assert watch.due("root", 0.0)
    assert not watch.due("root", 30.0)
    assert watch.due("root", 61.0)
    path = tmp_path / POLICY_REL_PATH
    path.parent.mkdir()
    path.write_text(STARTER_POLICY + "# a comment only\n")
    same = policy_diff.file_state(tmp_path)
    assert same.sha256 == approved
    assert not watch.should_alert("root", approved, same)
    path.write_text(STARTER_POLICY.replace("no_run: guide", "no_run: proceed"))
    changed = policy_diff.file_state(tmp_path)
    assert watch.should_alert("root", approved, changed)
    assert not watch.should_alert("root", approved, changed)
    path.write_text("not: [valid")
    broken = policy_diff.file_state(tmp_path)
    assert broken.sha256 is None
    assert watch.should_alert("root", approved, broken)
    path.unlink()
    assert watch.should_alert("root", approved, policy_diff.file_state(tmp_path))
