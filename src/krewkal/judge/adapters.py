"""Judge adapters: anthropic, openai_compatible, bedrock and decider (judge.md section 2).

Every adapter checks its host against the allowlist before any call, sends one post wrapped
as untrusted data, asks the provider for JSON where it can, and parses the answer strictly.
Keys come from the keychain at call time. Nothing here reads the environment.

- ``anthropic``: the Messages API over the standard-library client, with
  ``output_config.format`` set to a JSON schema for the verdict. The one text block of the
  answer is parsed whole. Forced tool use is not used: current models reject it.
- ``openai_compatible``: ``<base_url>/chat/completions`` with
  ``response_format: json_object``; the one choice's content is parsed whole.
- ``bedrock``: the Converse API through ``boto3`` (the optional ``bedrock`` extra, imported
  only when a Bedrock profile is used), with a forced tool whose input is the verdict. The
  endpoint is pinned to the region's runtime host, proxies from the environment are off,
  the AWS profile is the configured one, and the host's addresses must be public.
- ``decider``: four ``noul`` questions in one request to the local decider server; the
  response must hold exactly those answers (a top-level ``latency_ms`` is allowed).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from krewkal.judge.keys import KeyStore, read_key
from krewkal.judge.net import (
    TIMEOUT_S,
    HttpResponse,
    Resolver,
    Transport,
    check_host,
    is_loopback,
    public_address,
    system_resolver,
)
from krewkal.judge.prompt import SYSTEM_PROMPT, PostInput, decider_state, wrap_post
from krewkal.judge.verdict import (
    DECIDER_QUESTIONS,
    SEVERITIES,
    VERDICTS,
    JudgeError,
    Verdict,
    decider_verdict,
    parse_verdict,
    verdict_from_object,
)

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2026-10-21"
OPENAI_URL_SUFFIX = "/chat/completions"
VERDICT_TOOL = "record_verdict"
MAX_TOKENS = 1024
#: The verdict shape given to providers that constrain output. The full schema (with the
#: verdict/severity coupling and limits) is checked on every answer afterwards.
OUTPUT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "severity", "confidence_pct", "reason"],
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "severity": {"type": "string", "enum": list(SEVERITIES)},
        "confidence_pct": {"type": "integer"},
        "reason": {"type": "string"},
    },
}
DECIDER_TOP_KEYS = frozenset({"model", "answers", "usage", "latency_ms"})
DECIDER_REQUIRED = frozenset({"model", "answers", "usage"})


class Adapter(Protocol):
    """One configured judge profile."""

    profile_type: str
    model: str

    def judge(self, post: PostInput) -> Verdict:
        """Review one post. Raises :class:`JudgeError`."""
        ...


def _json_body(response: HttpResponse) -> Any:
    if not 200 <= response.status < 300:
        raise JudgeError("http_error", f"HTTP {response.status}")
    try:
        return json.loads(response.body)
    except ValueError as exc:
        raise JudgeError("invalid_verdict", "the provider's response is not JSON") from exc


def _post(transport: Transport, url: str, headers: Mapping[str, str], payload: Any) -> Any:
    body = json.dumps(payload, ensure_ascii=True).encode("ascii")
    merged = {"content-type": "application/json", **headers}
    return _json_body(transport.post(url, merged, body, TIMEOUT_S))


@dataclass
class AnthropicAdapter:
    """The Anthropic Messages API."""

    model: str
    key_ref: str
    keys: KeyStore
    transport: Transport
    profile_type: str = "anthropic"

    def judge(self, post: PostInput) -> Verdict:
        """One Messages call with a JSON-schema output format."""
        check_host("anthropic", ANTHROPIC_URL)
        key = read_key(self.keys, self.key_ref)
        data = _post(
            self.transport,
            ANTHROPIC_URL,
            {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION},
            {
                "model": self.model,
                "max_tokens": MAX_TOKENS,
                "system": SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": wrap_post(post)}],
                "output_config": {"format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
            },
        )
        if not isinstance(data, dict) or data.get("stop_reason") != "end_turn":
            raise JudgeError("invalid_verdict", "the answer did not end normally")
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise JudgeError("invalid_verdict", "the answer has no content")
        texts = [b for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
        others = [
            b
            for b in blocks
            if not (
                isinstance(b, dict) and b.get("type") in ("text", "thinking", "redacted_thinking")
            )
        ]
        if len(texts) != 1 or others:
            raise JudgeError("invalid_verdict", "the answer is not exactly one text block")
        return parse_verdict(str(texts[0].get("text", "")))


@dataclass
class OpenAICompatibleAdapter:
    """``/chat/completions`` on OpenAI, a loopback server or an allowed host."""

    model: str
    base_url: str
    key_ref: str | None
    keys: KeyStore
    transport: Transport
    extra_hosts: Sequence[str] = ()
    profile_type: str = "openai_compatible"

    def judge(self, post: PostInput) -> Verdict:
        """One chat completion in JSON mode."""
        url = self.base_url.rstrip("/") + OPENAI_URL_SUFFIX
        _scheme, host, _port = check_host("openai_compatible", url, extra_hosts=self.extra_hosts)
        headers: dict[str, str] = {}
        if self.key_ref:
            headers["authorization"] = "Bearer " + read_key(self.keys, self.key_ref)
        elif not is_loopback(host):
            raise JudgeError("no_key", "a remote openai_compatible profile needs a key")
        data = _post(
            self.transport,
            url,
            headers,
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": wrap_post(post)},
                ],
                "response_format": {"type": "json_object"},
                "max_tokens": MAX_TOKENS,
            },
        )
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or len(choices) != 1:
            raise JudgeError("invalid_verdict", "the answer is not exactly one choice")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise JudgeError("invalid_verdict", "the choice has no text content")
        return parse_verdict(content)


BedrockClientFactory = Callable[[str, str, str | None], Any]


def boto3_client(region: str, endpoint: str, aws_profile: str | None) -> Any:
    """A Bedrock runtime client: pinned endpoint, no proxies, 5 s, no retries."""
    try:
        import boto3  # noqa: PLC0415 - optional extra, loaded only for Bedrock profiles
        from botocore.config import Config  # noqa: PLC0415
    except ImportError as exc:
        raise JudgeError(
            "not_installed", "Bedrock judges need the extra: pip install 'krewkal[bedrock]'"
        ) from exc
    session = boto3.Session(profile_name=aws_profile) if aws_profile else boto3.Session()
    config = Config(
        proxies={},
        connect_timeout=TIMEOUT_S,
        read_timeout=TIMEOUT_S,
        retries={"max_attempts": 1, "mode": "standard"},
    )
    return session.client(
        "bedrock-runtime", region_name=region, endpoint_url=endpoint, config=config
    )


@dataclass
class BedrockAdapter:
    """The Bedrock Converse API with a forced verdict tool."""

    model: str
    region: str
    aws_profile: str | None
    client_factory: BedrockClientFactory = boto3_client
    resolver: Resolver = system_resolver
    profile_type: str = "bedrock"

    def judge(self, post: PostInput) -> Verdict:
        """One Converse call; the answer must be exactly one call of the verdict tool."""
        endpoint = f"https://bedrock-runtime.{self.region}.amazonaws.com"
        _scheme, host, port = check_host("bedrock", endpoint, region=self.region)
        public_address(host, port, self.resolver)
        client = self.client_factory(self.region, endpoint, self.aws_profile)
        try:
            response = client.converse(
                modelId=self.model,
                system=[{"text": SYSTEM_PROMPT}],
                messages=[{"role": "user", "content": [{"text": wrap_post(post)}]}],
                inferenceConfig={"maxTokens": 400},
                toolConfig={
                    "tools": [
                        {
                            "toolSpec": {
                                "name": VERDICT_TOOL,
                                "description": "Record the verdict for the post.",
                                "inputSchema": {"json": dict(OUTPUT_SCHEMA)},
                            }
                        }
                    ],
                    "toolChoice": {"tool": {"name": VERDICT_TOOL}},
                },
            )
        except JudgeError:
            raise
        except Exception as exc:  # botocore raises many classes; none may leak a secret
            name = type(exc).__name__
            code = "timeout" if "Timeout" in name else "http_error"
            raise JudgeError(code, name) from exc
        message = ((response or {}).get("output") or {}).get("message") or {}
        blocks = message.get("content")
        if not isinstance(blocks, list) or len(blocks) != 1:
            raise JudgeError("invalid_verdict", "the answer is not exactly one block")
        use = blocks[0].get("toolUse") if isinstance(blocks[0], dict) else None
        if not isinstance(use, dict) or use.get("name") != VERDICT_TOOL:
            raise JudgeError("invalid_verdict", "the answer is not the verdict tool")
        return verdict_from_object(use.get("input"))


def parse_decider_response(data: Any) -> dict[str, float]:
    """Strict parse of a ``/v1/systemone`` answer to the four ``noul`` questions."""
    if not isinstance(data, dict):
        raise JudgeError("invalid_verdict", "the decider answer is not an object")
    keys = set(data)
    if keys - DECIDER_TOP_KEYS or not keys >= DECIDER_REQUIRED:
        raise JudgeError("invalid_verdict", "the decider answer has the wrong keys")
    latency = data.get("latency_ms")
    if latency is not None and (isinstance(latency, bool) or not isinstance(latency, int | float)):
        raise JudgeError("invalid_verdict", "latency_ms is not a number")
    answers = data["answers"]
    if not isinstance(answers, dict) or set(answers) != set(DECIDER_QUESTIONS):
        raise JudgeError("invalid_verdict", "the decider answered other questions")
    out: dict[str, float] = {}
    for name, answer in answers.items():
        if not isinstance(answer, dict) or set(answer) != {"type", "noul"}:
            raise JudgeError("invalid_verdict", f"answer {name} is not exactly type and noul")
        p = answer["noul"]
        if answer["type"] != "noul" or isinstance(p, bool) or not isinstance(p, int | float):
            raise JudgeError("invalid_verdict", f"answer {name} is not a noul answer")
        if not 0.0 <= float(p) <= 1.0:
            raise JudgeError("invalid_verdict", f"answer {name} is out of range")
        out[name] = float(p)
    return out


@dataclass
class DeciderAdapter:
    """The local decider server on loopback."""

    model: str
    base_url: str
    transport: Transport
    profile_type: str = "decider"

    def judge(self, post: PostInput) -> Verdict:
        """Four questions in one request; map the answers to a verdict."""
        url = self.base_url.rstrip("/") + "/v1/systemone"
        check_host("decider", url)
        data = _post(
            self.transport,
            url,
            {},
            {
                "state": decider_state(post),
                "questions": {
                    k: {"type": "noul", "instructions": v} for k, v in DECIDER_QUESTIONS.items()
                },
            },
        )
        return decider_verdict(parse_decider_response(data))
