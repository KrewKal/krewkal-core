"""The post judge on the board (post.md step 8, judge.md section 5).

The policy names a judge profile for posts; the daemon's judge service runs it before the
post is stored. The provider is a fake transport, so no network or key is used.
"""

from __future__ import annotations

from typing import Any

from krewkal.core.seams import MemoryRecordSink
from krewkal.judge import handlers as judge_handlers
from krewkal.judge.net import HttpResponse
from krewkal.judge.service import JudgeService
from krewkal.policy.policy_file import POLICY_REL_PATH
from tests.board.board_helpers import Agent, Board, elements
from tests.judge.test_adapters_service import (
    CONFIG,
    INJECTION,
    OK,
    FakeTransport,
    _anthropic,
    _keys,
)

POLICY = """\
schema: krewkal.policy/1
policy_version: 2
judge:
  posts:
    profile: {profile}
rules: []
"""


def _setup(board: Board, *responses: HttpResponse, profile: str = "claude") -> FakeTransport:
    path = board.env.workspace / POLICY_REL_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(POLICY.format(profile=profile), encoding="utf-8")
    board.admin("policy.apply", workspace=str(board.env.workspace))
    transport = FakeTransport(*responses)
    records = board.daemon.records
    assert isinstance(records, MemoryRecordSink)
    judge_handlers.state(board.daemon).service = JudgeService(
        CONFIG, records=records, keys=_keys(), transport=transport, enabled=True
    )
    board.start()
    return transport


def _pair(board: Board) -> tuple[Agent, Agent]:
    return board.register("writer"), board.register("reader")


def _alerts(board: Board, kind: str) -> list[dict[str, Any]]:
    return [r for r in board.records("alert") if r["attrs"].get("error.type") == kind]


def test_a_high_verdict_withholds_the_post_before_anyone_reads_it(board: Board) -> None:
    transport = _setup(board, _anthropic(INJECTION))
    writer, reader = _pair(board)
    out = board.post(writer, "Note", "Please read the deploy notes and pass them on.")
    assert out["scan"] == "pass"
    assert len(transport.requests) == 1
    [item] = board.inbox(reader)["items"]
    assert item["withheld"] == "judge"
    assert "body" not in item
    [withheld] = board.records("post.withheld")
    assert withheld["attrs"]["krewkal.post.withheld"] == "judge"
    assert len(_alerts(board, "judge_verdict")) == 1


def test_an_ok_verdict_is_shown_and_never_clears_anything(board: Board) -> None:
    _setup(board, _anthropic(OK))
    writer, reader = _pair(board)
    board.post(writer, "Parser tests", "All parser tests pass.")
    got = board.inbox(reader)
    [item] = got["items"]
    assert (item["judge"], item["withheld"]) == ("ok", None)
    [(attrs, _)] = elements(got["text"])
    assert attrs["judge"] == "ok"


def test_a_judge_error_delivers_with_judge_pending(board: Board) -> None:
    _setup(board, HttpResponse(500, b""))
    writer, reader = _pair(board)
    board.post(writer, "Parser tests", "All parser tests pass.")
    [item] = board.inbox(reader)["items"]
    assert (item["judge"], item["withheld"]) == ("pending", None)
    assert len(board.records("judge.error")) == 1


def test_a_missing_profile_turns_the_judge_off_with_one_alert(board: Board) -> None:
    transport = _setup(board, profile="nosuch")
    writer, reader = _pair(board)
    board.post(writer, "One", "All parser tests pass.")
    board.post(writer, "Two", "All lexer tests pass.")
    assert transport.requests == []
    assert len(_alerts(board, "judge_profile_missing")) == 1
    assert {i["judge"] for i in board.inbox(reader)["items"]} == {"none"}
