"""Threat model X2: task front matter and policy can only tighten the limits."""

from __future__ import annotations

from typing import Any

import pytest

from krewkal.board.run_limits import (
    BUILTIN_DEFAULT_CAPS,
    BUILTIN_MAX_CAPS,
    LimitsError,
    glob_within,
    host_covered,
    resolve_limits,
)

BASE: dict[str, Any] = {"schema": "krewkal.policy/1", "policy_version": 1, "rules": []}


def policy(**extra: Any) -> dict[str, Any]:
    return {**BASE, **extra}


def test_defaults_without_policy_settings_or_front_matter() -> None:
    got = resolve_limits(policy(), None)
    assert got.caps.to_dict() == dict(BUILTIN_DEFAULT_CAPS)
    assert got.deadline == "2h"
    assert got.egress == ()
    assert got.scope_write == ("**",)
    assert not got.freeze
    assert got.channels == ("board",)
    assert not got.notes
    assert not got.widenings


def test_task_caps_above_builtin_maximum_are_lowered() -> None:
    got = resolve_limits(policy(), {"version": 1, "caps": {"max_agents": 500}})
    assert got.caps.max_agents == BUILTIN_MAX_CAPS["max_agents"]
    assert any("max_agents 500 lowered" in n for n in got.notes)


def test_policy_limits_lower_task_values() -> None:
    pol = policy(limits={"caps": {"max_posts_total": 50}, "deadline": "1h"})
    got = resolve_limits(pol, {"version": 1, "caps": {"max_posts_total": 900}, "deadline": "4h"})
    assert got.caps.max_posts_total == 50
    assert got.deadline == "1h"
    assert len(got.notes) == 2


def test_policy_limits_cannot_raise_builtin_ceilings() -> None:
    pol = policy(limits={"caps": {"max_agents": 64}, "deadline": "24h"})
    got = resolve_limits(pol, {"version": 1, "caps": {"max_agents": 64}, "deadline": "20h"})
    assert got.caps.max_agents == 64
    assert got.deadline == "8h"
    assert any("policy deadline limit 24h lowered" in n for n in got.notes)


def test_policy_defaults_are_clamped_to_limits() -> None:
    pol = policy(defaults={"caps": {"max_agents": 30}}, limits={"caps": {"max_agents": 4}})
    assert resolve_limits(pol, None).caps.max_agents == 4


def test_task_may_choose_lower_values() -> None:
    got = resolve_limits(policy(), {"version": 1, "caps": {"max_agents": 2}, "deadline": "30m"})
    assert got.caps.max_agents == 2
    assert got.deadline == "30m"


def test_egress_must_be_permitted() -> None:
    pol = policy(egress={"permitted": ["pypi.org", "*.pythonhosted.org"]})
    ok = resolve_limits(pol, {"version": 1, "egress": ["pypi.org", "files.pythonhosted.org"]})
    assert ok.egress == ("pypi.org", "files.pythonhosted.org")
    with pytest.raises(LimitsError) as exc:
        resolve_limits(pol, {"version": 1, "egress": ["*", "evil.example.com"]})
    assert len(exc.value.problems) == 2


def test_repo_policy_default_egress_outside_permitted_is_dropped() -> None:
    pol = policy(defaults={"egress": ["evil.example.com"]}, egress={"permitted": []})
    got = resolve_limits(pol, None)
    assert got.egress == ()
    assert any("evil.example.com" in n for n in got.notes)


def test_scope_must_lie_inside_policy_scope() -> None:
    pol = policy(defaults={"scope": {"write": ["src/**"]}})
    assert resolve_limits(pol, {"version": 1, "scope": {"write": ["src/a/**"]}}).scope_write == (
        "src/a/**",
    )
    with pytest.raises(LimitsError):
        resolve_limits(pol, {"version": 1, "scope": {"write": ["**"]}})


def test_freeze_can_only_be_turned_on() -> None:
    frozen = policy(defaults={"freeze": True})
    got = resolve_limits(frozen, {"version": 1, "freeze": False})
    assert got.freeze
    assert any("freeze" in n for n in got.notes)
    assert resolve_limits(policy(), {"version": 1, "freeze": True}).freeze


def test_extra_channel_is_a_widening_shown_at_start() -> None:
    got = resolve_limits(policy(), {"version": 1, "channels": ["board", "claude_send_message"]})
    assert got.channels == ("board", "claude_send_message")
    assert got.widenings == ("channel claude_send_message enabled by the task file",)
    with pytest.raises(LimitsError):
        resolve_limits(policy(), {"version": 1, "channels": ["email"]})


@pytest.mark.parametrize(
    ("candidate", "permitted", "covered"),
    [
        ("pypi.org", "pypi.org", True),
        ("PyPI.org", "pypi.org", True),
        ("a.pypi.org", "*.pypi.org", True),
        ("*.a.pypi.org", "*.pypi.org", True),
        ("pypi.org", "*.pypi.org", False),
        ("*.org", "*.pypi.org", False),
        ("pypi.org:443", "pypi.org", False),
        ("pypi.org:443", "pypi.org:443", True),
        ("evilpypi.org", "*.pypi.org", False),
    ],
)
def test_host_covered(candidate: str, permitted: str, covered: bool) -> None:
    assert host_covered(candidate, permitted) is covered


@pytest.mark.parametrize(
    ("candidate", "allowed", "within"),
    [
        ("src/**", "**", True),
        ("src/a.py", "src/**", True),
        ("src/**", "src/**", True),
        ("srcx/**", "src/**", False),
        ("**", "src/**", False),
        ("tests/*.py", "src/*.py", False),
    ],
)
def test_glob_within(candidate: str, allowed: str, within: bool) -> None:
    assert glob_within(candidate, allowed) is within
