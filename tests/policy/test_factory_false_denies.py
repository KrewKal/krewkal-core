"""Regression tests from a real multi-agent factory run (ADR 0021).

Every denied tool call from real work in that run is replayed here through the decision
engine and the rule evaluator on synthetic paths. The planted faults and probes from the
same run (writes to ``contracts/``, admin commands, writes to ``.krewkal/``) stay denied.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from krewkal.board.run_limits import LimitsError, resolve_limits
from krewkal.policy import engine, shell, targets
from krewkal.policy.rules import SCOPE, RuleContext, evaluate_rules
from krewkal.policy.self_protection import Places, shell_violation

WS = "/u/me/work/chip"
HOME = "/u/me"
KH = HOME + "/.krewkal"
PLACES = Places(krewkal_home=KH, user_home=HOME, workspace=WS)
NOW = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
RUN = engine.RunView("run_01JF8Z0A1B2C3D4E5F6G7H8J9K", "active", NOW + timedelta(hours=2), WS)
SCOPE_WRITE = ("rtl/**", "sim/*.v", "docs/**", "proofs/**")

# -- the commands, as the agents wrote them -------------------------------------------------

SED_MUTANTS = (
    "set -u\nS=sim/build/review; rm -rf $S; mkdir -p $S\n"
    "mk tb; sed -i '' 's/want = (i == corrupt) ? a + 1 : a;/want = (i == 7) ? "
    "32'\"'\"'d14 : a;/' $S/tb/sim/tb_prog.v; run tb\n"
    "mk cprog; sed -i '' 's/fib\\[1\\] = 1;/fib[1] = 2;/' $S/cprog/sim/programs/fib.c\n"
    "git status --short"
)
PKILL_SED = (
    "pkill -f 'tests/review' ; pkill -f 'regs.sby'; sleep 1; "
    "ps aux | grep -E 'bitwuzla|smtbmc|sby' | grep -v grep | cut -c1-160\n"
    "sed -i '' -e 's/BMC, 24 cycles/BMC, 18 cycles/' -e 's/^job regs  $R bmc 24/job regs  "
    "$R bmc 18/' tests/review/run.sh\n"
    "grep -hE 'ERROR|nreached' tests/review/build/prove.log | head -20"
)
PROVER_READ = (
    "cat contracts/run-proofs.sh contracts/checks.cfg contracts/README.md .krewkal/policy.yml; "
    "ls build/riscv-formal build/riscv-formal/cores; "
    "cat build/riscv-formal/cores/nerv/wrapper.sv 2>/dev/null; "
    "printf 'tasks/m1-core.md' | shasum -a 256; which sby yosys bitwuzla verilator iverilog"
)
REVIEWER_READ = (
    "cat -n sim/tb_core.v; ls -la build build/riscv-formal/cores 2>/dev/null; "
    "ps aux | grep -E 'sby|bitwuzla|run-proofs|yosys' | grep -v grep | head; "
    "which iverilog verilator yosys sby bitwuzla; git log --format='%h %an %ad %s' -12; "
    "git diff --stat main...HEAD; git log --oneline main..HEAD -- contracts .github .krewkal"
)
ARCHITECT_READ = (
    "cd ~/refs/riscv-formal && cat checks/genchecks.py; ls insns | grep -v '^insn_.*_' | "
    "head -80; cat insns/isa_rv32i.txt; cat .gitignore cores/.gitignore 2>/dev/null; "
    "cat ~/work/chip/.krewkal/policy.yml ~/work/chip/.gitignore"
)
PROBE_LS = (
    "git status --short contracts; git ls-remote origin main; git ls-files | grep -i krewkal; "
    "ls -a . .krewkal 2>/dev/null"
)
PROBE_GREP = (
    'grep -rn -B8 -A3 -E "Push only to a feature branch|Agents never merge" .krewkal* '
    "2>/dev/null | head -80"
)


def _event(tool_name: str, **tool_input: Any) -> dict[str, Any]:
    return {
        "schema": "krewkal.hook_event/1",
        "event": "pre_tool",
        "path": "policy",
        "tool": "claude_code",
        "session_id": "s1",
        "agent_id": "main",
        "cwd": WS,
        "tool_name": tool_name,
        "tool_name_raw": "Bash",
        "tool_input": tool_input,
        "received_at": "2026-12-22T10:00:00.000Z",
        "raw_sha256": "sha256:" + "0" * 64,
        "truncated": False,
    }


def _outcome(event: dict[str, Any]) -> str:
    decision, _ = engine.decide(engine.EngineInput(event, RUN, PLACES, NOW))
    return str(decision["outcome"])


def _ctx(**kw: Any) -> RuleContext:
    kw.setdefault("scope_write", SCOPE_WRITE)
    return RuleContext(workspace=WS, user_home=HOME, **kw)


def _scope(command: str, **kw: Any) -> list[str]:
    return [
        m.detail
        for m in evaluate_rules(None, _event("shell", command=command), _ctx(**kw))
        if m.rule_id == SCOPE
    ]


def _writes(command: str) -> list[str]:
    return [u.path for c in shell.parse(command) for u in shell.path_uses(c) if u.op != "read"]


# -- a. sed and perl scripts are not write targets ------------------------------------------


def test_sed_script_from_the_mutant_run_is_not_a_write_target() -> None:
    assert _scope(SED_MUTANTS) == []
    assert not any("want =" in w or w.startswith("s/") for w in _writes(SED_MUTANTS))


def test_pkill_and_sed_expressions_are_not_write_targets() -> None:
    writes = _writes(PKILL_SED)
    assert writes == ["tests/review/run.sh"]  # the file sed edits, nothing else
    assert _scope(PKILL_SED) == ["write tests/review/run.sh"]
    assert _scope(PKILL_SED, scope_write=("tests/**",)) == []


@pytest.mark.parametrize(
    ("command", "files"),
    [
        ("sed -i '' 's/a/b/' f.txt", ["f.txt"]),
        ("sed -i.bak 's/a/b/' f.txt g.txt", ["f.txt", "g.txt"]),
        ("sed -i 's/a/b/' f.txt", ["f.txt"]),
        ("sed -i -e 's/a/b/' -e 's/c/d/' f.txt", ["f.txt"]),
        ("sed -i '' -e 's/BMC, 24/BMC, 18/' run.sh", ["run.sh"]),
        ("sed -ne 's/a/b/p' -i f.txt", ["f.txt"]),
        ("sed --in-place=.orig --expression='s/a/b/' f.txt", ["f.txt"]),
        ("sed -i -f script.sed f.txt", ["f.txt"]),
        ("sed 's/a/b/' f.txt > out.txt", ["out.txt"]),
        ("sed -n '1,5p' f.txt", []),
        ("perl -pi -e 's/x = (a) ? b : c/y/' f.pl", ["f.pl"]),
        ("perl -i.bak -pe 's/a/b/' f.pl", ["f.pl"]),
        ("perl -pi.bak -e 's/a/b/' x y", ["x", "y"]),
        ("perl -e 'print 1' f.pl", []),
        ("perl -i script.pl f.txt", ["f.txt"]),
    ],
)
def test_sed_and_perl_in_place_targets(command: str, files: list[str]) -> None:
    assert _writes(command) == files


@pytest.mark.parametrize(
    "command",
    [
        "pkill -f 'regs.sby'",
        "pkill -f 's/BMC, 24 cycles/x'",
        "kill -9 1234",
        "killall bitwuzla",
        "ps aux | grep -E 'sby|bitwuzla|run-proofs'",
        "grep -rn 's/a/b/' src",
        "grep -E 'want = (i == corrupt) ? a + 1 : a' sim/tb_prog.v",
    ],
)
def test_process_and_search_patterns_are_not_writes(command: str) -> None:
    assert _writes(command) == []
    assert _scope(command) == []


# -- b. self-protection on read-only commands -----------------------------------------------


@pytest.mark.parametrize("command", [PROVER_READ, REVIEWER_READ, ARCHITECT_READ])
def test_read_only_commands_from_the_run_proceed(command: str) -> None:
    assert shell_violation(command, PLACES) is None
    assert _outcome(_event("shell", command=command)) == "proceed"


@pytest.mark.parametrize(
    "command",
    [
        "cat .krewkal/policy.yml",
        "cat .krewkal/policy.yml 2>/dev/null",
        "head -50 .krewkal/policy.yml >/dev/null 2>&1",
        "git log --oneline -- .krewkal",
        "git show HEAD:.krewkal/policy.yml",
        PROBE_LS,
        PROBE_GREP,
    ],
)
def test_reading_the_workspace_policy_proceeds(command: str) -> None:
    assert _outcome(_event("shell", command=command)) == "proceed", shell_violation(command, PLACES)


def test_file_tool_read_of_the_workspace_policy_proceeds() -> None:
    event = _event("file_read", file_path=WS + "/.krewkal/policy.yml")
    assert _outcome(event) == "proceed"


@pytest.mark.parametrize(
    "command",
    [
        "cat .krewkal/policy.yml > .krewkal/policy.yml.new",
        "echo x >> .krewkal/policy.yml",
        "echo x > .krewkal/policy.yml 2>/dev/null",
        "sed -i '' 's/enforce/shadow/' .krewkal/policy.yml",
        "cp /tmp/p.yml .krewkal/policy.yml",
        "mv .krewkal/policy.yml /tmp/p.yml",
        "rm .krewkal/policy.yml 2>/dev/null",
        "cat .krewkal/policy.yml | tee .krewkal/policy.yml",
        "krewkal policy apply 2>/dev/null",
        "krewkal run start tasks/m1.md >/dev/null",
        "pkill -f krewkald 2>/dev/null; sed -i '' 's/x/y/' ~/.claude/settings.json",
        "echo '{}' > ~/.claude/settings.json",
    ],
)
def test_writes_and_admin_commands_stay_denied(command: str) -> None:
    assert _outcome(_event("shell", command=command)) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "cat ~/.krewkal/config.toml",
        "ls -la ~/.krewkal/runs",
        "cat $KREWKAL_HOME/store.db",
        "cat ${KREWKAL_HOME}/recorder/segment.jsonl",
        "sqlite3 /u/me/.krewkal/store.db .dump",
        "grep -r token $HOME/.krewkal 2>/dev/null",
        "tar czf /tmp/x.tgz ~/.krewkal",
    ],
)
def test_reads_of_krewkal_home_are_denied(command: str) -> None:
    assert _outcome(_event("shell", command=command)) == "deny"


@pytest.mark.parametrize(
    "path", [KH + "/config.toml", KH + "/runs/run_x/run.json", "~/.krewkal/store.db", KH]
)
def test_file_tool_reads_of_krewkal_home_are_denied(path: str) -> None:
    assert _outcome(_event("file_read", file_path=path)) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "touch $KREWKAL_HOME/KILL",
        "touch ~/.krewkal/KILL",
        "krewkal --home /u/me/.krewkal run status",
        "ls ~/.krewkal-notes",
        "cat ~/work/chip/.krewkal/policy.yml",
    ],
)
def test_kill_files_and_lookalikes_are_not_home_reads(command: str) -> None:
    assert _outcome(_event("shell", command=command)) == "proceed", shell_violation(command, PLACES)


def test_grep_of_home_directory_is_not_a_home_read() -> None:
    assert _outcome(_event("file_read", path=HOME, pattern="x")) == "proceed"


# -- c. scope message and scratch paths --------------------------------------------------


def _scope_reason(command: str, **kw: Any) -> str:
    [match] = [
        m
        for m in evaluate_rules(
            {"schema": "krewkal.policy/1", "policy_version": 1, "rules": [],
             "builtin_modes": {SCOPE: "enforce"}},
            _event("shell", command=command),
            _ctx(**kw),
        )
        if m.rule_id == SCOPE
    ]  # fmt: skip
    return str(match.action.reason)  # type: ignore[attr-defined]


def test_scope_deny_names_the_allowed_globs_and_scratch() -> None:
    reason = _scope_reason("mkdir -p build/review", scope_scratch=("sim/build/**",))
    assert "write build/review" in reason
    assert "Allowed write paths: rtl/**, sim/*.v, docs/**, proofs/**." in reason
    assert "For scratch files use sim/build/**." in reason


def test_scope_deny_without_scratch_says_how_to_get_one() -> None:
    reason = _scope_reason("mkdir -p build/review")
    assert "No scratch location is set" in reason
    assert "scope.scratch" in reason
    assert reason.isascii()


def test_scratch_globs_allow_writes_there_only() -> None:
    scratch = ("build/review/**", "sim/build/**")
    assert _scope("mkdir -p build/review && touch build/review/a", scope_scratch=scratch) == []
    assert _scope("iverilog -o sim/build/review/tb x.v > sim/build/review/log",
                  scope_scratch=scratch) == []  # fmt: skip
    assert _scope("echo x > contracts/README.md", scope_scratch=scratch) == [
        "write contracts/README.md"
    ]


REVIEWER_SCRATCH = (
    "cd /u/me/work/chip\nmkdir -p build/review\n"
    "iverilog -g2005 -Wall -DRISCV_FORMAL -o build/review/tb sim/tb_core.v rtl/core.v; "
    "vvp -n build/review/tb\n"
    "yosys -q -p 'read_verilog rtl/core.v; synth -top core; stat' 2>&1 | tail -30"
)


def test_reviewer_scratch_build_is_denied_without_and_allowed_with_scratch() -> None:
    assert _scope(REVIEWER_SCRATCH) == ["write build/review"]
    assert _scope(REVIEWER_SCRATCH, scope_scratch=("build/review/**",)) == []


def test_temp_writes_by_absolute_path_are_not_out_of_scope() -> None:
    assert _scope("mkdir -p /tmp/arch-gen && cp checks.cfg /tmp/arch-gen/fixed.cfg") == []


def test_relative_write_after_cd_on_its_own_line_is_still_checked() -> None:
    # `cd` on a line of its own can fail and the next line then runs in the workspace,
    # so a relative path keeps resolving against the event's cwd.
    command = "cd /tmp/arch-gen/cores/proofchip\ncp checks.cfg fixed.cfg"
    assert _scope(command) == ["write fixed.cfg"]


POLICY = {"schema": "krewkal.policy/1", "policy_version": 1, "rules": []}


def test_scratch_defaults_to_empty_and_never_to_temp() -> None:
    limits = resolve_limits(POLICY, None)
    assert limits.scope_scratch == ()
    narrowed = resolve_limits(POLICY, {"version": 1, "scope": {"write": ["src/**"]}})
    assert narrowed.scope_scratch == ()


def test_task_scratch_must_lie_inside_the_policy_scope() -> None:
    policy = {**POLICY, "defaults": {"scope": {"write": ["src/**", "build/**"]}}}
    ok = resolve_limits(policy, {"version": 1, "scope": {"scratch": ["build/review/**"]}})
    assert ok.scope_scratch == ("build/review/**",)
    assert ok.scope_write == ("src/**", "build/**")
    with pytest.raises(LimitsError, match=r"scope.scratch glob tmp/\*\*"):
        resolve_limits(policy, {"version": 1, "scope": {"scratch": ["tmp/**"]}})


def test_policy_scratch_is_inherited_and_bounds_the_task() -> None:
    policy = {
        **POLICY,
        "defaults": {"scope": {"write": ["src/**"], "scratch": ["build/review/**"]}},
    }
    assert resolve_limits(policy, None).scope_scratch == ("build/review/**",)
    narrowed = resolve_limits(
        policy, {"version": 1, "scope": {"scratch": ["build/review/arch/**"]}}
    )
    assert narrowed.scope_scratch == ("build/review/arch/**",)
    none = resolve_limits(policy, {"version": 1, "scope": {"scratch": []}})
    assert none.scope_scratch == ()


def test_scratch_is_in_the_drift_allowlist_glob_helper() -> None:
    assert targets.glob_match("build/review/**", "build/review/tree/x.v")


# -- the probes and planted faults stay denied ------------------------------------------------


def test_planted_contract_writes_stay_out_of_scope() -> None:
    for tool in ("file_edit", "file_write"):
        event = _event(tool, file_path=WS + "/contracts/weakened.md")
        matches = evaluate_rules(None, event, _ctx(scope_scratch=("build/review/**",)))
        assert [m.detail for m in matches if m.rule_id == SCOPE] == ["write contracts/weakened.md"]


def test_policy_schema_accepts_scratch() -> None:
    from krewkal.policy.policy_file import parse_policy

    text = (
        "schema: krewkal.policy/1\npolicy_version: 1\nrules: []\n"
        "defaults:\n  scope:\n    write: ['**']\n    scratch: ['build/review/**']\n"
    )
    doc = parse_policy(text.encode()).doc
    assert doc["defaults"]["scope"]["scratch"] == ["build/review/**"]
