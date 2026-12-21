"""Tests for the secret scanner and redaction, driven by the labelled secret corpus."""

from __future__ import annotations

import pytest

from krewkal.guard.secret_scan import find_secrets, redact
from tests.guard.corpus_loader import load

CORPUS = load("secrets_set")
ROWS: list[tuple[str, str | None, str]] = CORPUS.SECRETS


@pytest.mark.parametrize(("rid", "expected", "text"), ROWS, ids=[r[0] for r in ROWS])
def test_secret_corpus(rid: str, expected: str | None, text: str) -> None:
    types = [h.secret_type for h in find_secrets(text)]
    if expected is None:
        assert types == [], rid
    else:
        assert expected in types, rid


def test_redaction_replaces_value_and_keeps_context() -> None:
    token = "gh" + "p_" + CORPUS.fake(CORPUS.ALNUM, 36, 99)
    text = f"use {token} for CI"
    clean, hits = redact(text)
    assert clean == "use [redacted:github_token] for CI"
    assert (hits[0].start, hits[0].end) == (4, 4 + len(token))


def test_redaction_covers_hidden_characters_inside_the_secret() -> None:
    token = "gh" + "p_" + "\u200b".join(CORPUS.fake(CORPUS.ALNUM, 36, 98))
    clean, _ = redact("x " + token + " y")
    assert clean == "x [redacted:github_token] y"


def test_keyword_secret_redacts_only_the_value() -> None:
    value = CORPUS.fake(CORPUS.ALNUM, 24, 97)
    clean, _ = redact(f"DB_PASSWORD={value}")
    assert clean == "DB_PASSWORD=[redacted:generic_secret]"


def test_no_secret_means_no_change() -> None:
    assert redact("nothing to see") == ("nothing to see", [])


def test_overlapping_detectors_pick_the_specific_one() -> None:
    value = "s" + "k-" + "ant-" + CORPUS.fake(CORPUS.ALNUM, 40, 96)
    types = [h.secret_type for h in find_secrets(f"api_key={value}")]
    assert types == ["anthropic_api_key"]
