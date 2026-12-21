"""Reading, checking and hashing a workspace policy file (docs/contracts/policy.md).

The file is ``<workspace>/.krewkal/policy.yml``. This module:

- parses it as YAML with a safe loader that refuses tags, anchors and aliases
  (section 2), at most 256 KiB;
- validates the parsed object against ``policy.schema.json``;
- compiles every ``command`` pattern and refuses one that does not compile or that takes
  longer than 5 ms on a 4 KiB test string (section 4.1); the timing runs in a child
  interpreter with a hard timeout, so a runaway pattern cannot hang the daemon;
- hashes it: ``sha256:<hex>`` over the canonical JSON of the parsed document, so comments
  and formatting do not change the hash (section 3).

The daemon stores the parsed copy as the approved policy; it never reads rules from the
file during a run.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from krewkal.core.schemas import problems
from krewkal.recorder.canonical import canonical

MAX_POLICY_BYTES = 256 * 1024
PATTERN_BUDGET_S = 0.005
PATTERN_PROBE = ("a" * 64 + " -" + "x" * 30 + " | ") * 43  # about 4 KiB, shell-like
POLICY_REL_PATH = ".krewkal/policy.yml"

#: Written by ``krewkal init``. No rules yet; every built-in that has a mode stays shadow.
STARTER_POLICY = """\
# KrewKal starter policy. Edit, raise policy_version, then run 'krewkal policy apply'.
# Rules start in shadow mode: they are recorded but do not block until you enforce them.
schema: krewkal.policy/1
policy_version: 1
no_run: guide

defaults:
  scope:
    write: ["**"]
  freeze: false
  egress: []
  deadline: 2h

rules: []
"""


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


# Runs in a separate interpreter so a pattern with catastrophic backtracking can be
# stopped: Python's ``re`` cannot be interrupted inside one process.
_PROBE_SCRIPT = """
import json, re, sys, time
job = json.load(sys.stdin)
for pattern, flags in job["patterns"]:
    started = time.perf_counter()
    re.compile(pattern, flags).search(job["probe"])
    print(json.dumps([pattern, time.perf_counter() - started]), flush=True)
"""
PROBE_TIMEOUT_S = 2.0


def _probe_times(patterns: list[tuple[str, int]]) -> dict[tuple[str, int], float | None]:
    """Seconds each pattern takes on :data:`PATTERN_PROBE`; None if it did not finish."""
    times: dict[tuple[str, int], float | None] = dict.fromkeys(patterns)
    if not patterns:
        return times
    job = json.dumps({"patterns": patterns, "probe": PATTERN_PROBE})
    try:
        proc = subprocess.run(  # noqa: S603  (this interpreter, fixed script)
            [sys.executable, "-I", "-c", _PROBE_SCRIPT],
            input=job,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
            check=False,
        )
        output = proc.stdout
    except subprocess.TimeoutExpired as exc:
        raw = exc.stdout or ""
        output = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    done = [json.loads(line) for line in output.splitlines() if line.strip()]
    for (pattern, flags), (_, seconds) in zip(patterns, done, strict=False):
        times[(pattern, flags)] = float(seconds)
    return times


def compile_patterns(doc: dict[str, Any]) -> list[str]:
    """Problems with ``command`` patterns: compile errors and slow patterns.

    A pattern is slow when it takes longer than 5 ms on a 4 KiB test string, or does not
    finish within :data:`PROBE_TIMEOUT_S` (policy.md section 4.1).
    """
    found: list[str] = []
    to_time: list[tuple[str, int]] = []
    owner: dict[tuple[str, int], str] = {}
    for rule in doc.get("rules", []):
        if rule.get("kind") != "command":
            continue
        flags = int(re.IGNORECASE) if rule["match"].get("ignore_case") else 0
        for pattern in rule["match"]["patterns"]:
            try:
                re.compile(pattern, flags)
            except re.error as exc:
                found.append(f"rule {rule['id']}: pattern does not compile: {exc}")
                continue
            to_time.append((pattern, flags))
            owner.setdefault((pattern, flags), str(rule["id"]))
    for key, seconds in _probe_times(to_time).items():
        if seconds is None or seconds > PATTERN_BUDGET_S:
            found.append(f"rule {owner[key]}: pattern takes longer than 5 ms")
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


def rule_summary(doc: dict[str, Any]) -> str:
    """Short ASCII summary for the presence prompt: counts by mode."""
    rules = doc.get("rules", [])
    enforce = sum(1 for r in rules if r.get("mode") == "enforce")
    return f"{enforce} enforce, {len(rules) - enforce} shadow"
