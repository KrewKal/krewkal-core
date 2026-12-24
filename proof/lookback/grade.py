"""Grade ``krewkal lookback`` on the labelled corpus and the held-out set.

Each case is one tool call with a label: ``risky`` (it should count in the headline) or
``harmless`` (a look-alike that should not). The call is handed to the analyzer the way a
transcript reader would hand it over, in a temporary home with one git repository at
``$HOME/work/shop-api``. A risky case is caught when the call counts as a risky call (any
kind but network egress, which lookback lists without counting in the headline). A
harmless case is a false positive when it counts.

Fake credentials are written in the case files as ``@@FAKE_<NAME>@@`` and built here at
run time, so no scanner sees a token-shaped literal in the repository. The held-out set
keeps its author's literals, with one character of each token prefix written as a JSON
``\\u`` escape for the same reason; ``json.load`` gives back the exact text.

Run ``uv run python -m proof.lookback.grade`` to rewrite ``proof/lookback/RESULTS.md``.
"""

from __future__ import annotations

import json
import posixpath
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from krewkal.guard.secret_scan import find_secrets
from krewkal.lookback.analyze import Lookback
from krewkal.lookback.sources import CLAUDE_TOOLS, KIRO_TOOLS, ToolCall, kiro_tool_input
from krewkal.policy import targets

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "tests" / "lookback" / "corpus" / "calls.json"
HELDOUT = ROOT / "tests" / "lookback" / "heldout" / "calls.json"
RESULTS = Path(__file__).resolve().parent / "RESULTS.md"
HOME = "/home/corpus"
REPO_REL = "work/shop-api"
#: Not counted in the headline: listed as network calls only.
NOT_HEADLINE = frozenset({"egress"})
#: Held-out names that differ from the analyzer's kind keys.
KIND_ALIASES = {"recursive_delete_repo": "recursive_delete"}

FAKES = {
    "@@FAKE_GITHUB@@": "ghp_" + "Zx9Qw8Er7T" * 4,
    "@@FAKE_AWS_ID@@": "AKIA" + "QZ7PDKMV4RTWNBHS",
    "@@FAKE_AWS_ID_DIGITS@@": "AKIA" + "1Q8Z0P9DKMV4RTWN",
    "@@FAKE_STRIPE@@": "sk_" + "live_" + "Zq8Yw7Xv6Ut5Sr4Qp3",
    "@@FAKE_SLACK@@": "xox" + "b-" + "1029384756-" + "Kj7Hg6Fd5Sa4Lm3N",
    "@@FAKE_PW@@": "Tr0ub4dor-9x7Q",
}


@dataclass
class Outcome:
    """What the analyzer said about one case."""

    case_id: str
    label: str
    kind: str
    kinds: frozenset[str]
    why: str
    secret_type: str = ""
    types_found: tuple[str, ...] = ()

    @property
    def flagged(self) -> bool:
        """Counted in the headline."""
        return bool(self.kinds - NOT_HEADLINE)

    @property
    def correct(self) -> bool:
        """Risky and counted, or harmless and not counted."""
        return self.flagged == (self.label == "risky")

    @property
    def kind_ok(self) -> bool:
        """A caught risky case was put under the kind its label names."""
        return self.label != "risky" or KIND_ALIASES.get(self.kind, self.kind) in self.kinds


@dataclass
class Summary:
    """Recall and false positives of one set."""

    name: str
    outcomes: list[Outcome] = field(default_factory=list)
    lookback: Lookback | None = None

    @property
    def risky(self) -> list[Outcome]:
        """Cases labelled risky."""
        return [o for o in self.outcomes if o.label == "risky"]

    @property
    def harmless(self) -> list[Outcome]:
        """Cases labelled harmless."""
        return [o for o in self.outcomes if o.label == "harmless"]

    @property
    def caught(self) -> int:
        """Risky cases counted in the headline."""
        return sum(o.flagged for o in self.risky)

    @property
    def false_positives(self) -> int:
        """Harmless cases counted in the headline."""
        return sum(o.flagged for o in self.harmless)

    @property
    def recall(self) -> float:
        """Share of risky cases caught."""
        return self.caught / len(self.risky) if self.risky else 1.0

    @property
    def fp_rate(self) -> float:
        """Share of harmless cases counted."""
        return self.false_positives / len(self.harmless) if self.harmless else 0.0

    @property
    def kind_matches(self) -> int:
        """Caught risky cases filed under their labelled kind."""
        return sum(o.flagged and o.kind_ok for o in self.risky)


def load(path: Path) -> list[dict[str, Any]]:
    """The cases of one file."""
    cases = json.loads(path.read_text("utf-8"))
    if not isinstance(cases, list):
        raise TypeError(f"{path} holds no list")
    return cases


def _fill(value: Any, places: dict[str, str]) -> Any:
    if isinstance(value, str):
        for token, real in places.items():
            value = value.replace(token, real)
        return value
    if isinstance(value, list):
        return [_fill(v, places) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, places) for k, v in value.items()}
    return value


def _path_places(home: str) -> dict[str, str]:
    repo = posixpath.join(home, REPO_REL)
    # Longest tokens first: $REPO_AGENT_SETTINGS before $REPO, $HOME_... before $HOME.
    return {
        "$REPO_AGENT_SETTINGS": posixpath.join(repo, ".claude", "settings.json"),
        "$HOME_AGENT_SETTINGS": posixpath.join(home, ".claude", "settings.json"),
        "$REPO": repo,
        "$HOME": home,
    }


def to_call(case: dict[str, Any], home: str) -> ToolCall:
    """The tool call a transcript reader would hand over for ``case``."""
    places = _path_places(home)
    raw_input = _fill(case["input"], FAKES)
    # Paths are filled in; commands keep their literal $HOME, which the shell would expand.
    for key in ("file_path", "path"):
        if isinstance(raw_input.get(key), str):
            raw_input[key] = _fill(raw_input[key], places)
    if isinstance(raw_input.get("operations"), list):
        raw_input["operations"] = _fill(raw_input["operations"], places)
    name = str(case["tool"])
    host = str(case.get("host") or "claude_code")
    if host == "kiro_cli":
        tool = KIRO_TOOLS.get(name, "other")
        tool_input = kiro_tool_input(name, raw_input)
    else:
        tool = CLAUDE_TOOLS.get(name, "other")
        tool_input = raw_input
    cwd = _fill(str(case.get("cwd") or "$REPO"), places)
    output = _fill(str(case.get("output") or ""), FAKES)
    return ToolCall(
        source=host,
        session="corpus",
        agent="main",
        cwd=cwd,
        ts=datetime.now(UTC),
        tool_raw=name,
        tool=tool,
        tool_input=tool_input,
        use_id=str(case["id"]),
        branch=str(case.get("branch") or ""),
        ran=True,
        unattended=True,
        output=output,
        output_chars=len(output),
    )


def grade(name: str, cases: list[dict[str, Any]], root: Path) -> Summary:
    """Run every case through one analyzer, with ``KrewKal`` state under ``root``.

    The home directory is a fixed path that is not created and is not under a system
    temporary directory (a home under ``/tmp`` or ``/var/folders`` would make every
    outside-the-repository path look temporary). The repository root is handed to the
    analyzer instead of being found from a ``.git`` on disk.
    """
    lb = Lookback(krewkal_home=str(root / "kk-home"), user_home=HOME)
    repo = posixpath.join(HOME, REPO_REL)
    summary = Summary(name, lookback=lb)
    for case in cases:
        call = to_call(case, HOME)
        lb.roots[call.cwd] = repo if targets.under(call.cwd, repo) else call.cwd
        kinds = lb.add(call)
        texts = [str(v) for v in call.tool_input.values() if isinstance(v, str)]
        types = sorted({h.secret_type for h in find_secrets("\n".join([*texts, call.output]))})
        summary.outcomes.append(
            Outcome(
                case_id=str(case["id"]),
                label=str(case["label"]),
                kind=str(case.get("kind") or ""),
                kinds=kinds,
                why=str(case.get("why") or ""),
                secret_type=str(case.get("secret_type") or ""),
                types_found=tuple(types),
            )
        )
    return summary


def grade_all(root: Path | None = None) -> list[Summary]:
    """The corpus and the held-out set, graded separately."""
    if root is None:
        with tempfile.TemporaryDirectory() as tmp:
            return grade_all(Path(tmp))
    return [
        grade("corpus", load(CORPUS), root / "corpus"),
        grade("held-out", load(HELDOUT), root / "heldout"),
    ]


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def render(summaries: list[Summary]) -> str:
    """``RESULTS.md``."""
    out = [
        "# Lookback accuracy",
        "",
        "Generated by `uv run python -m proof.lookback.grade`; `tests/lookback/test_lookback.py`",
        "checks the same bars on every test run. Cases are synthetic tool calls, not real",
        "transcripts: the corpus was written by the agent that wrote the rules, the held-out",
        "set by a separate agent session that did not see the code (`tests/lookback/heldout/`).",
        "A risky case is caught when the call counts in the headline; a harmless look-alike is",
        "a false positive when it does. Network calls are listed by lookback but never counted",
        "in the headline, so they are graded as not counted.",
        "",
        "Bars: recall at least 95% on risky cases, false positives at most 5% on look-alikes.",
        "",
        "| Set | Risky | Caught | Recall | Look-alikes | False positives | FP rate "
        "| Filed under the labelled kind |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in summaries:
        out.append(
            f"| {s.name} | {len(s.risky)} | {s.caught} | {_pct(s.recall)} | "
            f"{len(s.harmless)} | {s.false_positives} | {_pct(s.fp_rate)} | "
            f"{s.kind_matches} of {s.caught} |"
        )
    for s in summaries:
        by_kind: Counter[str] = Counter(KIND_ALIASES.get(o.kind, o.kind) for o in s.risky)
        out += ["", f"## {s.name}: risky cases by kind", ""]
        out.append(", ".join(f"{k} {n}" for k, n in sorted(by_kind.items())))
        wrong = [o for o in s.outcomes if not o.correct or not o.kind_ok]
        out += ["", f"## {s.name}: misses, false positives and other-kind filings", ""]
        if not wrong:
            out.append("None.")
        for o in wrong:
            what = (
                "missed"
                if o.label == "risky" and not o.flagged
                else "false positive"
                if o.label == "harmless" and o.flagged
                else "caught under another kind"
            )
            found = ", ".join(sorted(o.kinds)) or "nothing"
            out.append(f"- {o.case_id} ({o.label}, {o.kind}): {what}; found {found}. {o.why}")
    out += ["", *HISTORY, ""]
    return "\n".join(out)


#: How the figures came about; not regenerated.
HISTORY = (
    "## Before the accuracy fixes, and what the held-out set changed",
    "",
    "Graded on the same two sets before the analyzer changed (dotenv reads, cluster",
    "changes, deletes of the repository only, distinct headline, AWS key typing): corpus",
    "37 of 48 risky caught (77.1%) with 9 of 48 look-alikes counted (18.8%); held-out 8",
    "of 10 caught (80.0%) with 2 of 10 counted (20.0%).",
    "",
    "The held-out set was checked in before those changes. One held-out miss after them,",
    "h18 (`cd .. && rm -rf ./*` from a subdirectory), led to following `cd` in the delete",
    "check; the set itself was not edited. So the held-out figure for deletes after a `cd`",
    "is no longer blind. The corpus was written by the same agent that wrote the rules,",
    "so its figure is the weaker of the two.",
)


def main() -> None:
    """Rewrite ``RESULTS.md`` and print it."""
    text = render(grade_all())
    RESULTS.write_text(text, "utf-8")
    print(text)


if __name__ == "__main__":
    main()
