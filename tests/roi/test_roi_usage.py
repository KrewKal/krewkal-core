"""Prices, transcript reading and the shim's usage call (report.md section 4)."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from krewkal.connectors.shim import main as shim
from krewkal.connectors.shim.transcript import read_usage, transcript_paths
from krewkal.core import rpc
from krewkal.roi.prices import cost_usd_micros, format_usd, model_key, price_for


@pytest.mark.parametrize(
    ("model", "key"),
    [
        ("claude-opus-5-5", ("opus", "5.5")),
        ("claude-haiku-4-5-20251001", ("haiku", "4.5")),
        ("us.anthropic.claude-sonnet-4-5-20250929-v1:0", ("sonnet", "4.5")),
        ("claude-opus-4-20250514", ("opus", "4")),
        ("claude-opus-4-1@20250805", ("opus", "4.1")),
        ("claude-sonnet-5", ("sonnet", "5")),
        ("gpt-5", None),
    ],
)
def test_model_key(model: str, key: tuple[str, str] | None) -> None:
    assert model_key(model) == key


def test_cost_matches_the_pricing_page_example() -> None:
    # Pricing page worked example: Opus 5.5, 50,000 input and 15,000 output tokens = $0.50
    # in tokens (the $0.08 session runtime there is a Managed Agents charge, not tokens).
    assert (
        cost_usd_micros(
            "claude-opus-5-5",
            "base",
            input_tokens=50_000,
            output_tokens=15_000,
            cache_read_tokens=0,
            cache_write_tokens=0,
        )
        == 500_000
    )
    # Same with 40,000 of the input as cache reads: $0.04 + $0.008 + $0.30.
    assert (
        cost_usd_micros(
            "claude-opus-5-5",
            "base",
            input_tokens=10_000,
            output_tokens=15_000,
            cache_read_tokens=40_000,
            cache_write_tokens=0,
        )
        == 348_000
    )


def test_cache_writes_and_long_tier() -> None:
    five_min = cost_usd_micros(
        "claude-sonnet-4-6",
        "base",
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=1_000_000,
    )
    one_hour = cost_usd_micros(
        "claude-sonnet-4-6",
        "base",
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=1_000_000,
        cache_write_1h_tokens=1_000_000,
    )
    assert (five_min, one_hour) == (3_750_000, 6_000_000)
    base, long = price_for("claude-haiku-5-5"), price_for("claude-haiku-5-5", "long")
    assert base is not None
    assert long is not None
    assert (base.input, long.input) == (100_000, 500_000)
    assert price_for("claude-opus-5-5", "long") == price_for("claude-opus-5-5")
    assert (
        cost_usd_micros(
            "mystery",
            "base",
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cache_write_tokens=0,
        )
        is None
    )


@pytest.mark.parametrize(
    ("micros", "text"),
    [
        (0, "$0.00"),
        (1, "<$0.01"),
        (9_999, "<$0.01"),
        (57_000, "$0.06"),
        (1_234_567_890, "$1,234.57"),
    ],
)
def test_format_usd(micros: int, text: str) -> None:
    assert format_usd(micros) == text


def _assistant(msg_id: str, model: str, usage: dict[str, Any], **extra: Any) -> str:
    entry = {
        "type": "assistant",
        "uuid": msg_id + "-u",
        "message": {
            "id": msg_id,
            "model": model,
            "role": "assistant",
            "content": [{"type": "text", "text": "SECRET-PROMPT-TEXT"}],
            "usage": usage,
        },
        **extra,
    }
    return json.dumps(entry)


def write_transcript(path: Path) -> Path:
    lines = [
        json.dumps({"type": "user", "message": {"role": "user", "content": "SECRET-PROMPT-TEXT"}}),
        # One message written as two content-block lines; the last carries final usage.
        _assistant(
            "msg_1",
            "claude-opus-5-5",
            {
                "input_tokens": 10,
                "output_tokens": 1,
                "cache_read_input_tokens": 100,
                "cache_creation_input_tokens": 50,
            },
        ),
        _assistant(
            "msg_1",
            "claude-opus-5-5",
            {
                "input_tokens": 10,
                "output_tokens": 40,
                "cache_read_input_tokens": 100,
                "cache_creation_input_tokens": 50,
                "cache_creation": {"ephemeral_1h_input_tokens": 20},
            },
        ),
        _assistant("msg_2", "claude-opus-5-5", {"input_tokens": 5, "output_tokens": 7}),
        _assistant("msg_3", "claude-haiku-5-5", {"input_tokens": 150_000, "output_tokens": 3}),
        _assistant("msg_4", "<synthetic>", {"input_tokens": 999, "output_tokens": 999}),
        _assistant(
            "msg_5",
            "claude-opus-5-5",
            {"input_tokens": 777, "output_tokens": 777},
            isSidechain=True,
        ),
        'not json at all, but mentions "usage"',
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_read_usage_dedupes_and_tiers(tmp_path: Path) -> None:
    path = write_transcript(tmp_path / "t.jsonl")
    items = {(i["model"], i["tier"]): i for i in read_usage(str(path), skip_sidechain=True).items()}
    opus = items[("claude-opus-5-5", "base")]
    assert opus == {
        "model": "claude-opus-5-5",
        "tier": "base",
        "input_tokens": 15,
        "output_tokens": 47,
        "cache_read_tokens": 100,
        "cache_write_tokens": 50,
        "cache_write_1h_tokens": 20,
        "messages": 2,
    }
    assert items[("claude-haiku-5-5", "long")]["input_tokens"] == 150_000
    assert ("<synthetic>", "base") not in items
    with_side = read_usage(str(path)).items()
    assert sum(i["input_tokens"] for i in with_side if i["model"] == "claude-opus-5-5") == 792


def test_read_usage_refuses_odd_paths(tmp_path: Path) -> None:
    write_transcript(tmp_path / "t.jsonl")
    (tmp_path / "t.txt").write_text("{}")
    os.symlink(tmp_path / "t.jsonl", tmp_path / "link.jsonl")
    for bad in ("t.txt", "link.jsonl", "missing.jsonl"):
        with pytest.raises(OSError):  # noqa: PT011 - each case fails in its own way
            read_usage(str(tmp_path / bad))
    with pytest.raises(OSError, match="absolute"):
        read_usage("relative.jsonl")


def test_transcript_paths_per_event() -> None:
    payload = {"transcript_path": "/a/main.jsonl", "agent_transcript_path": "/a/sub.jsonl"}
    assert transcript_paths("Stop", payload) == ["/a/main.jsonl"]
    assert transcript_paths("SessionEnd", payload) == ["/a/main.jsonl"]
    assert transcript_paths("SubagentStop", payload) == ["/a/sub.jsonl"]
    assert transcript_paths("PostToolUse", payload) == []


def test_shim_sends_numbers_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_transcript(tmp_path / "t.jsonl")
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_call(sock: str, method: str, params: dict[str, Any], **_: Any) -> Any:
        calls.append((method, params))
        return {}

    monkeypatch.setattr(rpc, "call", fake_call)
    home = tmp_path / "kk"
    home.mkdir()
    raw = json.dumps(
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "hook_event_name": "Stop",
            "transcript_path": str(path),
        }
    ).encode()
    out, err = io.StringIO(), io.StringIO()
    code = shim.run(
        ["claude_code", "Stop", "--home", str(home), "--path", "observe"],
        io.BytesIO(raw),
        out,
        err,
    )
    assert (code, out.getvalue()) == (0, "")
    methods = [m for m, _ in calls]
    assert methods == ["hook.decide", "usage.report"]
    params = calls[1][1]
    sent = json.dumps(params)
    assert "SECRET-PROMPT-TEXT" not in sent
    assert str(path) not in sent
    assert params["transcript_sha256"] == "sha256:" + hashlib.sha256(str(path).encode()).hexdigest()
    assert params["agent_id"] == "main"
    assert {m["model"] for m in params["models"]} == {"claude-opus-5-5", "claude-haiku-5-5"}


def test_shim_usage_failure_never_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(sock: str, method: str, params: dict[str, Any], **_: Any) -> Any:
        if method == "usage.report":
            raise rpc.DaemonUnreachableError("down")
        return {}

    monkeypatch.setattr(rpc, "call", broken)
    raw = json.dumps(
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "transcript_path": str(write_transcript(tmp_path / "t.jsonl")),
        }
    ).encode()
    out, err = io.StringIO(), io.StringIO()
    code = shim.run(
        ["claude_code", "Stop", "--home", str(tmp_path), "--path", "observe"],
        io.BytesIO(raw),
        out,
        err,
    )
    assert (code, out.getvalue(), err.getvalue()) == (0, "", "")
