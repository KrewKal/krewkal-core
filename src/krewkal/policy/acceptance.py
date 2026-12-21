"""Task text, reference paths and the advisory end-of-run acceptance check.

task-file.md sections 1.1 and 1.2: the task text for the off-task score comes from the
named sections; ``## Reference Documentation`` paths widen the non-task-artifact
allowlist; ``## Acceptance Criteria`` (code task) or the step headings under ``## Steps``
(SOP) are the criteria for the end-of-run check.

The end-of-run check is **advisory**. It never changes the run's state and never blocks
anything. For each criterion it looks for evidence in what the run left behind (the text
of ``done`` and ``status`` posts, and the workspace paths agents wrote): a criterion is
*covered* when one of its code-like tokens (a file, function or test name) appears in the
evidence, or when at least half of its content words do. That is a word match, not a test
run: a covered criterion may still be unmet, and an uncovered one may be met. The result
is recorded as ``run.acceptance_checked`` with counts only.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from krewkal.policy import lexical

CODE_TASK_TEXT = (
    "Description",
    "Background",
    "Technical Requirements",
    "Implementation Approach",
    "Acceptance Criteria",
)
SOP_TEXT = ("Overview", "Parameters", "Steps")
MAX_CRITERIA = 64
WORD_SHARE_PCT = 50

_H2 = re.compile(r"^## (?P<name>.+?)\s*$", re.MULTILINE)
_H3 = re.compile(r"^### (?P<name>.+?)\s*$", re.MULTILINE)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?P<item>.+?)\s*$", re.MULTILINE)
_PATHISH = re.compile(r"`?(?P<p>[\w.-]+(?:/[\w.*-]+)+/?|[\w-]+\.[A-Za-z0-9]{1,6})`?")


def sections(body: str) -> dict[str, str]:
    """Level-2 sections of a Markdown body, by heading text."""
    found = list(_H2.finditer(body))
    out: dict[str, str] = {}
    for i, match in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(body)
        out.setdefault(match.group("name"), body[match.end() : end].strip())
    return out


def task_text(body: str, fmt: Literal["code_task", "sop"], title: str = "") -> str:
    """The text the off-task score compares posts with."""
    parts = sections(body)
    names = CODE_TASK_TEXT if fmt == "code_task" else SOP_TEXT
    chunks = [title] + [parts[name] for name in names if name in parts]
    return "\n\n".join(c for c in chunks if c)


def reference_paths(body: str) -> tuple[str, ...]:
    """Workspace paths listed under ``## Reference Documentation``."""
    text = sections(body).get("Reference Documentation", "")
    out: list[str] = []
    for match in _PATHISH.finditer(text):
        path = match.group("p")
        if "://" in text[max(0, match.start() - 8) : match.start() + 3]:
            continue
        if not path.startswith("/") and ".." not in path.split("/"):
            out.append(path.strip("`"))
    return tuple(dict.fromkeys(out))[:64]


def acceptance_criteria(body: str, fmt: Literal["code_task", "sop"]) -> tuple[str, ...]:
    """Criteria for the end-of-run check."""
    parts = sections(body)
    if fmt == "code_task":
        block = parts.get("Acceptance Criteria", "")
        items = [m.group("item") for m in _BULLET.finditer(block)]
        if not items:
            items = [line.strip() for line in block.splitlines() if line.strip()]
    else:
        items = [m.group("name") for m in _H3.finditer(parts.get("Steps", ""))]
    return tuple(i[:300] for i in items if i)[:MAX_CRITERIA]


@dataclass(frozen=True)
class CriterionResult:
    """One criterion: covered or not, and how."""

    index: int
    covered: bool
    method: Literal["identifier", "words", "none"]


@dataclass(frozen=True)
class AcceptanceResult:
    """The advisory end-of-run check. ``passed`` means every criterion had evidence."""

    criteria: int
    covered: int
    items: tuple[CriterionResult, ...]

    @property
    def passed(self) -> bool:
        """True when every criterion had matching evidence (and there was at least one)."""
        return self.criteria > 0 and self.covered == self.criteria

    @property
    def message(self) -> str:
        """Plain summary for the person."""
        if self.criteria == 0:
            return "Advisory check: the task file lists no acceptance criteria."
        return (
            f"Advisory check: {self.covered} of {self.criteria} acceptance criteria have "
            "matching words in done or status posts or in written files. This is a word "
            "match, not a test run."
        )


def _content_stems(text: str) -> set[str]:
    toks = lexical.tokens(text)
    return {
        lexical.stem(w)
        for w in toks.words
        if lexical.stem(w) not in lexical.STOP_STEMS and len(w) > 2
    }


def check(
    criteria: Sequence[str], evidence: Iterable[str], written_paths: Iterable[str]
) -> AcceptanceResult:
    """Match each criterion against the evidence texts and written workspace paths."""
    texts = list(evidence)
    paths = [p.lower() for p in written_paths]
    blob = "\n".join(texts).lower() + "\n" + "\n".join(paths)
    names = {posixpath.basename(p) for p in paths} | {
        posixpath.splitext(posixpath.basename(p))[0] for p in paths
    }
    evidence_stems: set[str] = set()
    for text in texts:
        evidence_stems |= _content_stems(text)
    results: list[CriterionResult] = []
    for i, criterion in enumerate(criteria):
        codes = [c.strip("`'\"()") for c in lexical.tokens(criterion).code]
        if any(c and (c in blob or c in names) for c in codes):
            results.append(CriterionResult(i, True, "identifier"))
            continue
        stems = _content_stems(criterion)
        if stems and 100 * len(stems & evidence_stems) >= WORD_SHARE_PCT * len(stems):
            results.append(CriterionResult(i, True, "words"))
            continue
        results.append(CriterionResult(i, False, "none"))
    return AcceptanceResult(len(criteria), sum(r.covered for r in results), tuple(results))
