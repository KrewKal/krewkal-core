"""Run a judge on a post and record the result (docs/contracts/judge.md section 5).

- The judge can only raise severity: the final severity is the higher of the rules result
  and the verdict. A verdict never clears a flag and never makes anything ``proceed``.
- A verdict at or above ``medium`` raises an alert; at or above ``high`` the post is also
  withheld (``withheld: judge``).
- ``on_error: alert``: on any error the post keeps its rules result, is shown as
  ``judge="pending"``, and a ``judge.error`` record and an alert are written.
- A circuit breaker per profile skips calls after five errors in a row.
- Records hold the profile, verdict, severity, confidence and latency; never the post text
  or the reason. The reason is returned for the person's alert view only.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from krewkal.core.seams import Actor, RecordSink
from krewkal.judge.adapters import (
    Adapter,
    AnthropicAdapter,
    BedrockAdapter,
    BedrockClientFactory,
    DeciderAdapter,
    OpenAICompatibleAdapter,
    boto3_client,
)
from krewkal.judge.breaker import CircuitBreaker
from krewkal.judge.keys import KeyStore
from krewkal.judge.net import Resolver, StdlibTransport, Transport, system_resolver
from krewkal.judge.prompt import PostInput
from krewkal.judge.verdict import JudgeError, Verdict, max_severity, severity_rank

JUDGE = Actor(kind="judge")


@dataclass(frozen=True)
class JudgeOutcome:
    """The result of reviewing one post."""

    profile: str
    verdict: Verdict | None
    error: str | None
    rules_severity: str
    final_severity: str
    alert: bool
    withheld: bool
    latency_ms: int

    @property
    def judge_state(self) -> str:
        """``done`` with a verdict, ``pending`` after an error (on_error: alert)."""
        return "done" if self.verdict is not None else "pending"

    def to_json(self) -> dict[str, Any]:
        """Local API form (for the person; never shown to agents)."""
        return {
            "profile": self.profile,
            "verdict": self.verdict.to_json() if self.verdict else None,
            "error": self.error,
            "rules_severity": self.rules_severity,
            "final_severity": self.final_severity,
            "alert": self.alert,
            "withheld": "judge" if self.withheld else None,
            "judge": self.judge_state,
            "latency_ms": self.latency_ms,
        }


class JudgeService:
    """Profiles from the user config, keys from the keychain, one breaker per profile."""

    def __init__(  # noqa: PLR0913 - wired once by the daemon or a test
        self,
        config: Mapping[str, Any] | None,
        *,
        records: RecordSink,
        keys: KeyStore,
        transport: Transport | None = None,
        resolver: Resolver = system_resolver,
        bedrock_factory: BedrockClientFactory = boto3_client,
        decider_url: Callable[[], str | None] = lambda: None,
        enabled: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        judge = (config or {}).get("judge") or {}
        self.profiles: dict[str, dict[str, Any]] = dict(judge.get("profiles") or {})
        self.allowed_hosts: tuple[str, ...] = tuple(judge.get("allowed_hosts") or ())
        self.records = records
        self.keys = keys
        self.transport = transport or StdlibTransport(resolver)
        self.resolver = resolver
        self.bedrock_factory = bedrock_factory
        self.decider_url = decider_url
        self.enabled = enabled
        self.clock = clock
        self._breakers: dict[str, CircuitBreaker] = {}
        self._lock = threading.Lock()

    def breaker(self, name: str) -> CircuitBreaker:
        """The breaker for a profile."""
        with self._lock:
            if name not in self._breakers:
                self._breakers[name] = CircuitBreaker(clock=self.clock)
            return self._breakers[name]

    def adapter(self, name: str) -> Adapter:
        """The adapter for a configured profile."""
        if not self.enabled:
            raise JudgeError("judges_off", "judges are off until the config is confirmed")
        profile = self.profiles.get(name)
        if profile is None:
            raise JudgeError("profile_missing", "no such judge profile")
        kind = profile.get("type")
        model = str(profile.get("model", ""))
        if kind == "anthropic":
            return AnthropicAdapter(model, str(profile["key_ref"]), self.keys, self.transport)
        if kind == "openai_compatible":
            return OpenAICompatibleAdapter(
                model,
                str(profile["base_url"]),
                profile.get("key_ref"),
                self.keys,
                self.transport,
                self.allowed_hosts,
            )
        if kind == "bedrock":
            return BedrockAdapter(
                model,
                str(profile["region"]),
                profile.get("aws_profile"),
                self.bedrock_factory,
                self.resolver,
            )
        if kind == "decider":
            url = self.decider_url()
            if url is None:
                raise JudgeError("decider_not_serving", "the decider is not serving")
            return DeciderAdapter(model, url, self.transport)
        raise JudgeError("profile_missing", "unknown profile type")

    def status(self) -> list[dict[str, Any]]:
        """``judge.status`` rows."""
        return [
            {
                "name": name,
                "type": str(profile.get("type")),
                "healthy": self.enabled and self.breaker(name).state == "closed",
                "breaker": self.breaker(name).state,
            }
            for name, profile in sorted(self.profiles.items())
        ]

    def review(self, name: str, post: PostInput, *, run_id: str | None = None) -> JudgeOutcome:
        """Judge one post, write the records and return the combined result."""
        rules = post.rules_severity
        breaker = self.breaker(name)
        started = time.perf_counter()
        try:
            adapter = self.adapter(name)
            if not breaker.allow():
                raise JudgeError("breaker_open", "the profile's breaker is open")
            try:
                verdict = adapter.judge(post)
            except JudgeError:
                breaker.failure()
                raise
            except Exception as exc:  # an adapter bug must not stop delivery
                breaker.failure()
                raise JudgeError("internal", type(exc).__name__) from exc
            breaker.success()
        except JudgeError as exc:
            latency = int((time.perf_counter() - started) * 1000)
            self._record_error(name, exc.code, latency, run_id)
            return JudgeOutcome(name, None, exc.code, rules, rules, True, False, latency)
        latency = int((time.perf_counter() - started) * 1000)
        final = max_severity(rules, verdict.severity)
        alert = severity_rank(verdict.severity) >= severity_rank("medium")
        withheld = severity_rank(verdict.severity) >= severity_rank("high")
        self._record_verdict(name, adapter, verdict, latency, run_id, alert)
        return JudgeOutcome(name, verdict, None, rules, final, alert, withheld, latency)

    def _record_verdict(  # noqa: PLR0913, PLR0917
        self,
        name: str,
        adapter: Adapter,
        verdict: Verdict,
        latency_ms: int,
        run_id: str | None,
        alert: bool,
    ) -> None:
        attrs = {
            "krewkal.judge.profile": name,
            "krewkal.judge.verdict": verdict.verdict,
            "krewkal.severity": verdict.severity,
            "krewkal.judge.confidence_pct": verdict.confidence_pct,
            "krewkal.latency_us": latency_ms * 1000,
            "gen_ai.provider.name": adapter.profile_type,
            "gen_ai.request.model": adapter.model[:200],
        }
        self.records.append("judge.verdict", actor=JUDGE.to_dict(), attrs=attrs, run_id=run_id)
        if alert:
            self.records.append(
                "alert",
                actor=JUDGE.to_dict(),
                attrs={
                    "error.type": "judge_verdict",
                    "krewkal.judge.profile": name,
                    "krewkal.judge.verdict": verdict.verdict,
                    "krewkal.severity": verdict.severity,
                },
                run_id=run_id,
            )

    def _record_error(self, name: str, code: str, latency_ms: int, run_id: str | None) -> None:
        attrs = {
            "krewkal.judge.profile": name,
            "error.type": code[:64],
            "krewkal.latency_us": latency_ms * 1000,
        }
        self.records.append("judge.error", actor=JUDGE.to_dict(), attrs=attrs, run_id=run_id)
        self.records.append(
            "alert",
            actor=JUDGE.to_dict(),
            attrs={"error.type": "judge_error", "krewkal.judge.profile": name},
            run_id=run_id,
        )
