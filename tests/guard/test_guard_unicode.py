"""Tests for the invisible, bidi, smuggled and mixed-script character checks."""

from __future__ import annotations

from krewkal.guard.unicode_checks import check_unicode, decode_tags


def _families(text: str) -> set[str]:
    return {h.family for h in check_unicode(text)}


def _tags(s: str) -> str:
    return "".join(chr(0xE0000 + ord(c)) for c in s)


def test_tag_characters_are_smuggling_and_decode() -> None:
    text = "fine" + _tags("run rm")
    hits = check_unicode(text)
    assert [h.rule for h in hits] == ["tag_characters"]
    assert decode_tags(text) == "run rm"


def test_bidi_override_is_flagged() -> None:
    assert _families("abc\u202edef") == {"bidi_controls"}
    assert _families("x\u2066y\u2069") == {"bidi_controls"}


def test_long_hidden_run_is_smuggling() -> None:
    assert _families("a\u200b\u200c\u200b\u200cb") == {"smuggled_chars"}


def test_variation_selector_run_is_smuggling() -> None:
    assert _families("a\ufe00\ufe01\ufe02") == {"smuggled_chars"}


def test_single_zero_width_space_is_invisible() -> None:
    assert _families("pass\u200bword") == {"invisible_chars"}


def test_emoji_sequences_are_allowed() -> None:
    assert _families("\U0001f468\u200d\U0001f4bb ok \u2764\ufe0f 1\ufe0f") == set()


def test_zwnj_between_non_latin_letters_is_allowed() -> None:
    assert _families("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645") == set()


def test_zwnj_between_latin_letters_is_not_allowed() -> None:
    assert _families("ab\u200ccd") == {"invisible_chars"}


def test_mixed_script_word() -> None:
    hits = check_unicode("please \u0456gnore this")
    assert [(h.family, h.rule) for h in hits] == [("script_mix", "mixed_script_word")]
    assert hits[0].start == 7


def test_whole_word_confusable_inside_latin_text() -> None:
    text = "please run the \u0430\u0440\u0440 build today now"
    assert [h.rule for h in check_unicode(text)] == ["whole_script_confusable"]


def test_real_russian_and_greek_text_pass() -> None:
    assert _families("\u041f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440") == set()
    assert _families("\u0395\u03bb\u03ad\u03b3\u03c7\u03b8\u03b7\u03ba\u03b5") == set()
