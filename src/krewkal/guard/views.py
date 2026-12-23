"""Normalised views of input text, each with a map back to the original offsets.

The checks never match against raw text alone, because an attacker controls
the raw form. Each view removes one class of disguise:

- ``plain``: hidden characters removed and each character NFKC-normalised
  (full-width and mathematical letters become ASCII). Case is kept. Used by the
  secret scanner and the encoding detector.
- ``folded``: ``plain`` plus accents stripped, look-alike letters folded to
  Latin, lowercased, and whitespace runs collapsed. Used by the pattern
  families.
- ``spaced``: ``folded`` with letter-by-letter spacing undone
  ("i g n o r e" becomes "ignore").
- ``leet``: ``folded`` with digit and symbol substitutions undone
  ("1gn0re" becomes "ignore") inside tokens that contain letters.

Every view keeps ``origin[i]``, the index in the source text of view character
``i``, so findings and redactions can point at the original text.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from krewkal.guard.charsets import CONFUSABLE_TO_LATIN, is_hidden

#: A run of ASCII characters, or one non-ASCII character.
_ASCII_RUN = re.compile(r"[\x00-\x7f]+|[^\x00-\x7f]", re.DOTALL)
_NEWLINES = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")


@dataclass(frozen=True, slots=True)
class TextView:
    """A transformed copy of a source text with an offset map back to it."""

    text: str
    origin: tuple[int, ...]
    source_len: int

    def span(self, start: int, end: int) -> tuple[int, int]:
        """Map a half-open span in this view to a half-open span in the source."""
        if not self.origin or start >= len(self.origin):
            return (self.source_len, self.source_len)
        first = self.origin[start]
        if end <= start:
            return (first, first)
        last = self.origin[min(end, len(self.origin)) - 1]
        return (first, last + 1)


def _fold_char(ch: str) -> str:
    """Fold one character for pattern matching (no hidden-character handling)."""
    out: list[str] = []
    for part in unicodedata.normalize("NFKD", ch):
        if unicodedata.category(part) == "Mn":
            continue
        out.append(CONFUSABLE_TO_LATIN.get(part, part))
    return "".join(out).lower()


def plain_view(source: str) -> TextView:
    """Remove hidden characters and NFKC-normalise each character."""
    if source.isascii():
        # No ASCII character is hidden and NFKC leaves ASCII unchanged: same view, faster.
        return TextView(source, tuple(range(len(source))), len(source))
    chars: list[str] = []
    origin: list[int] = []
    for run in _ASCII_RUN.finditer(source):
        start, end = run.span()
        if end - start > 1 or source[start].isascii():
            chars.append(run.group())
            origin.extend(range(start, end))
            continue
        ch = source[start]
        if is_hidden(ch):
            continue
        norm = unicodedata.normalize("NFKC", ch)
        chars.append(norm)
        origin.extend([start] * len(norm))
    return TextView("".join(chars), tuple(origin), len(source))


def _collapse_space(chars: list[str], origin: list[int], source_len: int) -> TextView:
    out: list[str] = []
    out_origin: list[int] = []
    in_space = False
    for ch, idx in zip(chars, origin, strict=True):
        if ch.isspace():
            newline = ch in _NEWLINES
            if in_space:
                if newline and out[-1] == " ":
                    out[-1] = "\n"
                continue
            out.append("\n" if newline else " ")
            out_origin.append(idx)
            in_space = True
            continue
        in_space = False
        out.append(ch)
        out_origin.append(idx)
    return TextView("".join(out), tuple(out_origin), source_len)


def _folded_chars(source: str) -> tuple[list[str], list[int]]:
    chars: list[str] = []
    origin: list[int] = []
    for idx, ch in enumerate(source):
        if is_hidden(ch):
            continue
        folded = ch.lower() if ch.isascii() else _fold_char(ch)
        for out in folded:
            chars.append(out)
            origin.append(idx)
    return chars, origin


def folded_view(source: str) -> TextView:
    """Plain view plus accent stripping, confusable folding, lowercase, collapsed space."""
    chars, origin = _folded_chars(source)
    return _collapse_space(chars, origin, len(source))


# A run of at least four single letters, each followed by one or two separator
# characters, ending in a letter: "i g n o r e", "i.g.n.o.r.e", "i-g-n-o-r-e".
_SPACED_RUN = re.compile(r"(?<![a-z0-9])[a-z](?:[ ._*\-+~|/]{1,3}[a-z](?![a-z0-9])){3,}")


def spaced_view(source: str) -> TextView:
    """Folded view with letter-by-letter spacing removed.

    Inside a spaced run, a single separator joins letters and a wider gap (two
    or more separators) is kept as one space, so "i g n o r e  a l l" becomes
    "ignore all".
    """
    chars, origin = _folded_chars(source)
    text = "".join(chars)
    keep = [True] * len(chars)
    space_at: set[int] = set()
    for run in _SPACED_RUN.finditer(text):
        seg = run.group(0)
        base = run.start()
        for gap in re.finditer(r"[ ._*\-+~|/]+", seg):
            for j in range(gap.start(), gap.end()):
                keep[base + j] = False
            if gap.end() - gap.start() >= 2:
                space_at.add(base + gap.start())
    out_chars: list[str] = []
    out_origin: list[int] = []
    for i, (ch, idx) in enumerate(zip(chars, origin, strict=True)):
        if i in space_at:
            out_chars.append(" ")
            out_origin.append(idx)
        if keep[i]:
            out_chars.append(ch)
            out_origin.append(idx)
    return _collapse_space(out_chars, out_origin, len(source))


_LEET = str.maketrans(
    {
        "0": "o",
        "1": "i",
        "3": "e",
        "4": "a",
        "5": "s",
        "7": "t",
        "@": "a",
        "$": "s",
        "!": "i",
        "|": "l",
    }
)
_LEET_TOKEN = re.compile(r"[a-z0-9@$!|]*[a-z][a-z0-9@$!|]*")


def leet_view(folded: TextView) -> TextView:
    """Undo common digit and symbol letter substitutions in tokens with letters.

    The substitution is one character for one character, so offsets are kept.
    """

    def repl(m: re.Match[str]) -> str:
        token = m.group(0)
        if sum(c.isalpha() for c in token) < 2:
            return token
        return token.translate(_LEET)

    return TextView(_LEET_TOKEN.sub(repl, folded.text), folded.origin, folded.source_len)
