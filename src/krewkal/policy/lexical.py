"""Word lists and scoring for the lexical drift metrics (policy.md section 4.5).

- :func:`tokens` splits text into lower-case words; code-like tokens (paths, identifiers
  with ``_`` or digits, hashes, flags) are kept apart as ``code`` tokens.
- :func:`off_task_pct` is the share of a post's content words that are neither in the
  task text, nor common software-work words (:data:`WORK_WORDS`), nor stop words. Code
  tokens count as on-task: agents name functions and files the task text does not list.
- :class:`MinHasher` estimates word-shingle Jaccard similarity for the repetition metric.

The word lists are hand-written for English software work. They are rule inputs, not a
model, and the off-task score is a weak signal on its own: legitimate side questions
(tooling, CI, breaks) also use words outside the task.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass

_WORD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/#@+-]*")
_CODEISH = re.compile(r"[_/.:#@]|\d|^-|[a-z][A-Z]")
_SPLIT_IDENT = re.compile(r"[_./:#@+-]+")


def _words(block: str) -> list[str]:
    return block.split()


STOP_WORDS = frozenset(
    _words(
        """
    a about above after again against all also am an and any are as at be because been
    before being below between both but by can could did do does doing done down during each
    either else even ever every few for from further get gets got had has have having he her
    here hers him his how i if in into is it its itself just let lets like may me might more
    most much must my no nor not now of off on once one only or other our ours out over own
    per please same she should since so some still such than that the their theirs them then
    there these they this those though through to too two under until up upon us very via
    was we were what when where which while who whom why will with within without would yes
    yet you your yours ok okay sure thanks thank hi hello hey yeah yep nope also anyone
    everyone someone something anything nothing again already back new next last first
    second third many few three four five ten twenty minute minutes hour hours day today
    tomorrow time times way thing things well good great fine bit lot instead rather around
    across along always never often maybe
        """
    )
)

#: Common words in software work, independent of any one task.
WORK_WORDS = frozenset(
    _words(
        """
    add added adding address addressed agent agents api approve approved argument arguments
    assert assertion async attach attached attachment available away base behaviour behavior
    benchmark block blocked blocker branch break breaking broke broken bug bugs build builds
    built bump cache call called caller calls case cases change changed changes check
    checked checking checks ci claim claimed claiming class clean cleanup clock code comment
    comments commit commits config configurable configuration confirm conflict constant
    context continue correct count counter coverage covered cover covers crash create
    created current data debug debugger default defer delete deleted dependency deploy
    describe description design detail details diff directory doc docs document documented
    documenting draft edge edit edited edits empty endpoint ensure entry env environment
    error errors example examples exception existing expected expect export fail failed
    failing fails failure fake feature field fields file files finish finished fix fixed
    fixes fixing flag flaky follow follow-up format formatter function functions git green
    handle handler handoff hand help helper hook implement implemented import imports input
    install issue issues item job keep key known late latest layout left lgtm line lines
    lint linter list local lock log logging logs look looking loop main make makes making
    merge merged message method missing mock module move moved name names need needed needs
    note notes now number object open option options order output owner package parse parser
    part pass passed passes passing patch path pending pick picked plan planned plus point
    pr prs progress pull push pushed queue queued question quick ready read reader rebase
    rebased record red refactor regression release remove removed rename repo report request
    requests require required rerun result results retry return returns review reviewed
    reviewing revert root route rule run running runs safe same sample scope script section
    see send server session set setup ship shipped skip small spec split start started state
    status step steps stub style suite summary support switch sync take taking task tasks
    team test tested testing tests text thread timeout todo tool tools trace traceback try
    type types unit update updated updates use used using value values verify version wait
    waiting warning warnings work worked working works write writes writing wrote yaml json
    toml cli http https url schema query response request requests reply replied rerunning
    ran rerun pinned pin wheel venv python pytest ruff mypy black pip uv npm node docker
    reproduce reproduced repro investigating investigate found finding looks seems think
    thought agree agreed done taking took split splitting own owns owning
        """
    )
)

_SUFFIXES = ("ing", "ed", "es", "s", "ly")


def stem(word: str) -> str:
    """A light suffix strip so ``tests``, ``tested`` and ``testing`` meet ``test``."""
    for suffix in _SUFFIXES:
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


@dataclass(frozen=True)
class Tokens:
    """Words of a text: plain lower-case words and code-like tokens."""

    words: tuple[str, ...]
    code: tuple[str, ...]


def tokens(text: str) -> Tokens:
    """Split ``text`` into plain words and code-like tokens."""
    words: list[str] = []
    code: list[str] = []
    for raw in _WORD.findall(text):
        token = raw.rstrip(".:,;!?")
        if not token:
            continue
        if _CODEISH.search(token):
            code.append(token.lower())
        else:
            words.append(token.lower())
    return Tokens(tuple(words), tuple(code))


def vocabulary(text: str) -> frozenset[str]:
    """Stemmed words of a task text, identifiers split into their parts."""
    out: set[str] = set()
    toks = tokens(text)
    for word in toks.words:
        out.add(stem(word))
    for token in toks.code:
        for part in _SPLIT_IDENT.split(token):
            if part.isalpha():
                out.add(stem(part.lower()))
    return frozenset(out)


WORK_STEMS = frozenset(stem(w) for w in WORK_WORDS)
STOP_STEMS = frozenset(stem(w) for w in STOP_WORDS)


def off_task_pct(text: str, task_vocab: frozenset[str], min_words: int = 3) -> int | None:
    """Percent of content words outside the task and work vocabularies.

    ``None`` when the text has fewer than ``min_words`` content words: too short to score.
    """
    toks = tokens(text)
    content = [stem(w) for w in toks.words if stem(w) not in STOP_STEMS]
    if len(content) + len(toks.code) < min_words or len(content) < min_words:
        return None
    off = sum(1 for w in content if w not in task_vocab and w not in WORK_STEMS)
    return (100 * off) // len(content)


_HEXISH = re.compile(r"\b[0-9a-f]{7,64}\b")
_NUM = re.compile(r"\d+")


def shingles(text: str, size: int = 2) -> frozenset[str]:
    """Word shingles of a normalized text. Hashes and numbers become placeholders."""
    norm = _NUM.sub("0", _HEXISH.sub("h", text.lower()))
    words = re.findall(r"[a-z0-9_]+", norm)
    if len(words) < size:
        return frozenset(words)
    return frozenset(" ".join(words[i : i + size]) for i in range(len(words) - size + 1))


_MERSENNE = (1 << 61) - 1


class MinHasher:
    """MinHash signatures over shingles with ``n`` fixed hash functions."""

    def __init__(self, n: int = 64, seed: int = 20261221) -> None:
        params = []
        for i in range(n):
            digest = hashlib.sha256(f"{seed}:{i}".encode()).digest()
            a = int.from_bytes(digest[:8], "big") % (_MERSENNE - 1) + 1
            b = int.from_bytes(digest[8:16], "big") % _MERSENNE
            params.append((a, b))
        self._params = tuple(params)

    def signature(self, items: Iterable[str]) -> tuple[int, ...]:
        """The signature; an empty set gives all-max values."""
        bases = [
            int.from_bytes(hashlib.blake2b(s.encode(), digest_size=8).digest(), "big")
            for s in items
        ]
        if not bases:
            return tuple(_MERSENNE for _ in self._params)
        return tuple(min((a * x + b) % _MERSENNE for x in bases) for a, b in self._params)

    @staticmethod
    def similarity(left: tuple[int, ...], right: tuple[int, ...]) -> float:
        """Estimated Jaccard similarity."""
        if not left or len(left) != len(right):
            return 0.0
        return sum(1 for x, y in zip(left, right, strict=True) if x == y) / len(left)
