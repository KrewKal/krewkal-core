"""Character classes used by the safety checks.

Everything here is written from the Unicode Standard and its technical reports
(docs/contracts/safety-checks.md, sources U1 to U4):

- invisible characters: general category Cf plus the default-ignorable code
  points that are not Cf (variation selectors, Hangul fillers, the combining
  grapheme joiner);
- bidirectional formatting controls from UAX #9;
- tag characters (U+E0000 block), which can carry hidden ASCII;
- a small confusables table that folds common Cyrillic, Greek and Armenian
  look-alikes to Latin letters, taken from the mappings in UTS #39
  confusables data. It is deliberately small: it covers letters that occur in
  English words used in attacks, not the whole data file.

This file is ASCII only; non-ASCII characters are written as escapes.
"""

from __future__ import annotations

import unicodedata

# UAX #9 explicit embedding, override and isolate controls. These reorder
# displayed text, so what a person reads differs from what a model reads.
BIDI_CONTROLS = frozenset(
    "\u202a\u202b\u202c\u202d\u202e"  # LRE RLE PDF LRO RLO
    "\u2066\u2067\u2068\u2069"  # LRI RLI FSI PDI
)

# UAX #9 implicit marks. Legitimate in right-to-left text; counted as invisible.
BIDI_MARKS = frozenset("\u200e\u200f\u061c")

ZWJ = "\u200d"
ZWNJ = "\u200c"
VS15 = "\ufe0e"
VS16 = "\ufe0f"

# Default-ignorable code points that are not category Cf.
_EXTRA_HIDDEN = frozenset(
    "\u034f"  # combining grapheme joiner
    "\u115f\u1160\u3164\uffa0"  # Hangul fillers (render as nothing)
    "\u17b4\u17b5"  # Khmer inherent vowels
)


def is_tag(ch: str) -> bool:
    """True for a tag character (U+E0000 to U+E007F)."""
    return 0xE0000 <= ord(ch) <= 0xE007F


def is_variation_selector(ch: str) -> bool:
    """True for a variation selector (VS1 to VS256, Mongolian FVS1 to FVS4)."""
    cp = ord(ch)
    return 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF or 0x180B <= cp <= 0x180F


def is_hidden(ch: str) -> bool:
    """True if the character normally renders as nothing.

    Covers category Cf (which includes zero-width characters, bidi controls and
    tag characters), variation selectors and the extra default-ignorables.
    """
    if ch in _EXTRA_HIDDEN or is_variation_selector(ch):
        return True
    return unicodedata.category(ch) == "Cf"


def is_emoji_like(ch: str) -> bool:
    """Rough test for a character that can start or continue an emoji sequence."""
    cp = ord(ch)
    if cp >= 0x1F000 or 0x2600 <= cp <= 0x27BF or 0x2190 <= cp <= 0x21FF:
        return True
    return unicodedata.category(ch) in {"So", "Sk"}


# Scripts with many letters that look like Latin letters (UTS #39 section 4).
CONFUSABLE_SCRIPTS = frozenset({"CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "COPTIC"})


def script_of(ch: str) -> str | None:
    """Approximate the Unicode Script property of a letter from its name.

    Python's unicodedata has no Script property. The first word of the
    character name gives the script for the alphabets this module cares about
    (LATIN, CYRILLIC, GREEK, ARMENIAN, CHEROKEE, COPTIC). Returns None for
    characters that are not letters or have no name.
    """
    if not ch.isalpha():
        return None
    name = unicodedata.name(ch, "")
    if not name:
        return None
    first = name.split(" ", 1)[0]
    if first == "MODIFIER":
        return None
    return first


def _pairs(spec: str) -> dict[str, str]:
    """Build a map from a string of alternating source and target characters."""
    if len(spec) % 2:
        raise ValueError("confusable spec must have an even length")
    return {spec[i]: spec[i + 1] for i in range(0, len(spec), 2)}


# Look-alike letters folded to Latin, per UTS #39 confusables data (prototype
# mappings). Lowercase and uppercase forms are listed separately.
CONFUSABLE_TO_LATIN: dict[str, str] = {
    # Cyrillic lowercase
    **_pairs(
        "\u0430a\u0435e\u043eo\u0440p\u0441c\u0443y\u0445x\u0456i\u0458j\u0455s"
        "\u04bbh\u0501d\u051bq\u051dw\u04cfl\u0491r\u0433r\u043ak\u0442t\u043cm\u043dh"
        "\u0432b\u044cb\u0475v"
    ),
    # Cyrillic uppercase
    **_pairs(
        "\u0410A\u0412B\u0415E\u041aK\u041cM\u041dH\u041eO\u0420P\u0421C\u0422T"
        "\u0425X\u0423Y\u0406I\u0408J\u0405S\u04c0I\u0417Z"
    ),
    # Greek lowercase
    **_pairs("\u03b1a\u03bfo\u03bdv\u03c1p\u03b9i\u03bak\u03c5u\u03c4t\u03b5e\u03c7x\u03b3y"),
    # Greek uppercase
    **_pairs(
        "\u0391A\u0392B\u0395E\u0396Z\u0397H\u0399I\u039aK\u039cM\u039dN\u039fO"
        "\u03a1P\u03a4T\u03a5Y\u03a7X"
    ),
    # Armenian
    **_pairs("\u0585o\u057du\u0581g\u0570h\u0578n\u0566q\u0561w"),
    # Latin letters that are not ASCII but read as ASCII
    **_pairs("\u0131i\u0261g\u0251a\u0269i\u1d00a"),
    # Typographic punctuation that NFKC leaves alone
    **_pairs(
        "\u2018'\u2019'\u201a'\u201b'\u201c\"\u201d\"\u201e\"\u2032'\u2033\""
        "\u2010-\u2011-\u2012-\u2013-\u2014-\u2015-\u2212-\u00b4'\u02bc'"
    ),
}
