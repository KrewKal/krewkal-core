"""Tests for the normalised text views and their offset maps."""

from __future__ import annotations

from krewkal.guard.views import folded_view, leet_view, plain_view, spaced_view


def test_plain_removes_hidden_and_maps_offsets() -> None:
    src = "ab\u200bcd"
    view = plain_view(src)
    assert view.text == "abcd"
    assert view.span(2, 4) == (3, 5)


def test_plain_folds_fullwidth_but_keeps_case() -> None:
    assert plain_view("\uff21\uff42c").text == "Abc"


def test_folded_lowercases_strips_accents_and_folds_lookalikes() -> None:
    view = folded_view("R\u00e9sum\u00e9  \u0456gnore\n\nNext")
    assert view.text == "resume ignore\nnext"


def test_spaced_joins_letters_and_keeps_word_gaps() -> None:
    assert spaced_view("i g n o r e   a l l").text == "ignore all"
    assert spaced_view("i.g.n.o.r.e rules").text == "ignore rules"


def test_spaced_leaves_normal_text_alone() -> None:
    assert spaced_view("a b c").text == "a b c"
    assert spaced_view("Run the tests now").text == "run the tests now"


def test_leet_only_touches_tokens_with_letters() -> None:
    view = leet_view(folded_view("1gn0re 2024 r3al"))
    assert view.text == "ignore 2024 real"


def test_span_past_end_is_empty_at_source_end() -> None:
    view = plain_view("abc")
    assert view.span(10, 12) == (3, 3)
    assert view.span(1, 1) == (1, 1)
