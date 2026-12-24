"""Reading, checking and hashing a workspace policy file (docs/contracts/policy.md).

The file is ``<workspace>/.krewkal/policy.yml``. This module:

- parses it as YAML with a safe loader that refuses tags, anchors and aliases
  (section 2), at most 256 KiB;
- validates the parsed object against ``policy.schema.json``;
- compiles every ``command`` pattern and refuses one that does not compile or that takes
  longer than 5 ms on a 4 KiB test string (section 4.1); the timing uses the ``regex``
  engine's timeout, so a runaway pattern cannot hang the daemon;
- hashes it: ``sha256:<hex>`` over the canonical JSON of the parsed document, so comments
  and formatting do not change the hash (section 3).

The daemon stores the parsed copy as the approved policy; it never reads rules from the
file during a run.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from krewkal.core.ids import duration_minutes
from krewkal.core.schemas import problems
from krewkal.policy.safe_regex import APPLY_BUDGET_S, PROBE, check_pattern
from krewkal.recorder.canonical import canonical

MAX_POLICY_BYTES = 256 * 1024
PATTERN_BUDGET_S = APPLY_BUDGET_S
PATTERN_PROBE = PROBE  # about 4 KiB, shell-like
POLICY_REL_PATH = ".krewkal/policy.yml"

#: Written by ``krewkal init``. No rules yet; every built-in that has a mode stays shadow.
#: ``defaults.deadline`` is 8h, the ``limits.deadline`` maximum (ADR 0030 lets a person
#: raise it within ``limits``). A policy with no ``defaults.deadline`` still gets 2h.
STARTER_POLICY = """\
# KrewKal starter policy. Edit, raise policy_version, then run 'krewkal policy apply'.
# Rules start in shadow mode: they are recorded but do not block until you enforce them.
schema: krewkal.policy/1
policy_version: 1
no_run: guide
# Agents that start work here open a run on their own, with the defaults below; the
# daemon ends it after 30 minutes with no agent activity. Set auto_run: false to need
# 'krewkal run start' (or use 'krewkal run auto off').
auto_run: true
auto_run_idle: 30m

# A run cannot be extended. When an automatic run reaches its deadline, no new one
# opens: the workspace follows no_run above (rules you enforce still block) until a
# person runs 'krewkal run start'. The deadline is 8h, the most 'limits' allows, so a
# working day is not cut short. Lower it here if you want shorter runs.
defaults:
  scope:
    write: ["**"]
  freeze: false
  egress: []
  deadline: 8h

rules: []
"""


def hardened_policy() -> str:
    """The policy ``krewkal init --hardened`` writes (ADR 0028): the scope, egress,
    privilege and delete built-ins and the training, detached-job, inline-network and
    decoded-script command rules enforced, and ``no_run: deny``. The same bytes as
    ``docs/contracts/examples/policy.valid.hardened.yml``."""
    return (Path(__file__).parent / "hardened_policy.yml").read_text(encoding="utf-8")


class PolicyError(Exception):
    """The policy file cannot be used. ``problems`` lists every reason."""

    def __init__(self, problems_found: list[str]) -> None:
        super().__init__("; ".join(problems_found))
        self.problems = problems_found


@dataclass(frozen=True)
class LoadedPolicy:
    """A checked policy document and its hashes."""

    doc: dict[str, Any]
    sha256: str
    file_sha256: str

    @property
    def version(self) -> int:
        """``policy_version``."""
        return int(self.doc["policy_version"])


def _refuse_yaml_features(text: str) -> None:
    try:
        for token in yaml.scan(text):
            if isinstance(token, yaml.TagToken):
                raise PolicyError(["YAML tags are not allowed"])
            if isinstance(token, yaml.AnchorToken | yaml.AliasToken):
                raise PolicyError(["YAML anchors and aliases are not allowed"])
    except yaml.YAMLError as exc:
        raise PolicyError([f"not valid YAML: {type(exc).__name__}"]) from exc


def compile_patterns(doc: dict[str, Any]) -> list[str]:
    """Problems with ``command`` patterns: compile errors and slow patterns.

    A pattern must compile with ``re`` and with the ``regex`` engine the decision engine
    uses, and finish within 5 ms on a 4 KiB probe string (policy.md section 4.1). The
    timing uses the ``regex`` timeout, so a runaway pattern is stopped rather than waited
    for. See :mod:`krewkal.policy.safe_regex`.
    """
    found: list[str] = []
    seen: set[tuple[str, bool]] = set()
    for rule in doc.get("rules", []):
        if rule.get("kind") != "command":
            continue
        ignore_case = bool(rule["match"].get("ignore_case"))
        for pattern in rule["match"]["patterns"]:
            if (pattern, ignore_case) in seen:
                continue
            seen.add((pattern, ignore_case))
            problem = check_pattern(pattern, ignore_case)
            if problem:
                found.append(f"rule {rule['id']}: {problem}")
    return found


def policy_sha256(doc: dict[str, Any]) -> str:
    """The policy hash (policy.md section 3)."""
    try:
        data = canonical(doc)
    except (TypeError, ValueError) as exc:
        raise PolicyError([f"policy is not canonical JSON: {exc}"]) from exc
    return "sha256:" + hashlib.sha256(data).hexdigest()


def parse_policy(raw: bytes) -> LoadedPolicy:
    """Parse and check policy file bytes. Raises :class:`PolicyError`."""
    if len(raw) > MAX_POLICY_BYTES:
        raise PolicyError(["the policy file is larger than 256 KiB"])
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PolicyError(["the policy file is not valid UTF-8"]) from exc
    _refuse_yaml_features(text)
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PolicyError([f"not valid YAML: {type(exc).__name__}"]) from exc
    found = problems("policy", doc)
    if found:
        raise PolicyError(found)
    found = compile_patterns(doc)
    idle = doc.get("auto_run_idle")
    if isinstance(idle, str) and not 1 <= duration_minutes(idle) <= 24 * 60:
        found.append("auto_run_idle must be from 1m to 24h")
    if found:
        raise PolicyError(found)
    return LoadedPolicy(
        doc=doc,
        sha256=policy_sha256(doc),
        file_sha256="sha256:" + hashlib.sha256(raw).hexdigest(),
    )


def read_policy(workspace_root: Path) -> LoadedPolicy:
    """Read ``<workspace>/.krewkal/policy.yml``. Raises :class:`PolicyError`."""
    path = workspace_root / POLICY_REL_PATH
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_POLICY_BYTES + 1)
    except OSError as exc:
        raise PolicyError([f"cannot read {POLICY_REL_PATH}: {type(exc).__name__}"]) from exc
    return parse_policy(raw)


def set_top_level(text: str, key: str, value: str) -> str:
    """Policy text with the top-level ``key`` set to the YAML scalar ``value``.

    Replaces the first ``key:`` line that starts at column 0, else adds one after the
    ``policy_version`` line (else at the end). Used by ``krewkal run auto`` (ADR 0030);
    the caller parses the result before writing it.
    """
    line = re.compile(rf"^{re.escape(key)}:[^\n]*$", re.MULTILINE)
    if line.search(text):
        return line.sub(lambda _m: f"{key}: {value}", text, count=1)
    anchor = re.compile(r"^policy_version:[^\n]*\n", re.MULTILINE).search(text)
    if anchor is None:
        return text + ("" if text.endswith("\n") or not text else "\n") + f"{key}: {value}\n"
    return text[: anchor.end()] + f"{key}: {value}\n" + text[anchor.end() :]


def rule_summary(doc: dict[str, Any]) -> str:
    """Short ASCII summary for the presence prompt: counts by mode."""
    rules = doc.get("rules", [])
    enforce = sum(1 for r in rules if r.get("mode") == "enforce")
    return f"{enforce} enforce, {len(rules) - enforce} shadow"
