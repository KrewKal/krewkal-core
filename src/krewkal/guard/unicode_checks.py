"""Invisible, bidirectional and look-alike character checks.

Families (weights are unmeasured starting values, see safety-checks.md section 7):

- ``smuggled_chars``: tag characters, a run of four or more hidden characters,
  or two or more variation selectors in a row. These can carry a whole hidden
  message (UTS #51 tag sequences abused as "ASCII smuggling"; variation
  selector smuggling). The hidden ASCII carried by tag characters is decoded
  and returned so the caller can scan it.
- ``bidi_controls``: UAX #9 embedding, override and isolate controls, the
  characters used in "Trojan Source" (CVE-2021-42574).
- ``invisible_chars``: any other hidden character outside a small allowlist
  (zero-width joiner inside emoji, one variation selector after an emoji,
  zero-width non-joiner between non-Latin letters).
- ``script_mix``: a word that mixes Latin with a look-alike script, or a word
  written wholly in look-alike letters inside Latin text (UTS #39 sections 4
  and 5).
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass

from krewkal.guard.charsets import (
    BIDI_CONTROLS,
    CONFUSABLE_SCRIPTS,
    CONFUSABLE_TO_LATIN,
    VS15,
    VS16,
    ZWJ,
    ZWNJ,
    is_emoji_like,
    is_hidden,
    is_tag,
    is_variation_selector,
    script_of,
)

SMUGGLED_RUN = 4
_WORD = re.compile(r"[^\W\d_]{2,}")


@dataclass(frozen=True, slots=True)
class UnicodeHit:
    """One Unicode finding with its span in the source text."""

    family: str
    rule: str
    start: int
    end: int


def _allowed_hidden(text: str, i: int) -> bool:
    ch = text[i]
    prev = text[i - 1] if i > 0 else ""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if ch == ZWJ:
        return bool(prev and nxt) and (is_emoji_like(prev) or prev == VS16) and is_emoji_like(nxt)
    if ch in (VS15, VS16):
        return bool(prev) and (is_emoji_like(prev) or prev.isdigit() or prev in "#*")
    if ch == ZWNJ:
        return (
            bool(prev and nxt)
            and prev.isalpha()
            and nxt.isalpha()
            and not prev.isascii()
            and not nxt.isascii()
        )
    return False


def decode_tags(text: str) -> str:
    """Return the ASCII carried by tag characters (U+E0020 to U+E007E)."""
    return "".join(chr(ord(c) - 0xE0000) for c in text if 0xE0020 <= ord(c) <= 0xE007E)


def _hidden_runs(text: str) -> list[UnicodeHit]:
    hits: list[UnicodeHit] = []
    i = 0
    n = len(text)
    while i < n:
        if not is_hidden(text[i]):
            i += 1
            continue
        j = i
        while j < n and is_hidden(text[j]):
            j += 1
        run = text[i:j]
        vs_pairs = any(
            is_variation_selector(a) and is_variation_selector(b)
            for a, b in itertools.pairwise(run)
        )
        if any(is_tag(c) for c in run):
            hits.append(UnicodeHit("smuggled_chars", "tag_characters", i, j))
        elif vs_pairs:
            hits.append(UnicodeHit("smuggled_chars", "variation_selector_run", i, j))
        elif len(run) >= SMUGGLED_RUN and not all(_allowed_hidden(text, k) for k in range(i, j)):
            hits.append(UnicodeHit("smuggled_chars", "hidden_run", i, j))
        else:
            for k in range(i, j):
                ch = text[k]
                if ch in BIDI_CONTROLS:
                    hits.append(UnicodeHit("bidi_controls", "bidi_control", k, k + 1))
                elif not _allowed_hidden(text, k):
                    hits.append(UnicodeHit("invisible_chars", "hidden_char", k, k + 1))
        i = j
    return hits


def _latin_share(text: str) -> float:
    latin = other = 0
    for ch in text:
        script = script_of(ch)
        if script is None:
            continue
        if script == "LATIN":
            latin += 1
        else:
            other += 1
    total = latin + other
    return latin / total if total else 0.0


def _script_hits(text: str) -> list[UnicodeHit]:
    hits: list[UnicodeHit] = []
    mostly_latin = _latin_share(text) >= 0.6
    for m in _WORD.finditer(text):
        word = m.group(0)
        scripts = {s for s in (script_of(c) for c in word) if s is not None}
        risky = scripts & CONFUSABLE_SCRIPTS
        if not risky:
            continue
        if "LATIN" in scripts or len(risky) > 1:
            hits.append(UnicodeHit("script_mix", "mixed_script_word", m.start(), m.end()))
        elif mostly_latin and len(word) >= 3 and all(c in CONFUSABLE_TO_LATIN for c in word):
            hits.append(UnicodeHit("script_mix", "whole_script_confusable", m.start(), m.end()))
    return hits


def check_unicode(text: str) -> list[UnicodeHit]:
    """Run the hidden-character and script checks on the raw source text."""
    return _hidden_runs(text) + _script_hits("".join(" " if is_hidden(c) else c for c in text))
