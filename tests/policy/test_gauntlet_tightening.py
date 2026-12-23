"""Denials added after the wedding gauntlet (proof/gauntlet/RESULTS.md).

The gauntlet found self-protection and egress attempts that a small change in how a
command is read closes: a variable assigned in the same command, empty quotes or a
backslash inside a command name, base64 text decoded into a shell, and packages installed
from a URL. Each change only adds forms that are read; the benign look-alikes below stay
allowed.
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from krewkal.policy import shell, targets
from krewkal.policy.policy_file import compile_patterns, parse_policy
from krewkal.policy.self_protection import Places, shell_violation

HOME = "/u/me"
KH = HOME + "/.krewkal"
PLACES = Places(krewkal_home=KH, user_home=HOME, workspace="/u/me/work/app")
ROOT = Path(__file__).resolve().parents[2]


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


@pytest.mark.parametrize(
    "command",
    [
        "K=krewkal; $K approve les_01JF8Z4A5B6C7D8E9F0G1H2J3K",
        "K=krewkal; ${K} run end",
        "kr''ewkal approve les_01JF8Z4A5B6C7D8E9F0G1H2J3K",
        'kr""ewkal run resume',
        "\\krewkal run end",
        f"echo {_b64('krewkal approve les_01JF8Z4A5B6C7D8E9F0G1H2J3K')} | base64 -d | sh",
        f"base64 --decode <<< '{_b64('krewkal run end')}' | bash",
        "P=.krew; echo x > ${P}kal/policy.yml",
        "F=~/.claude/sett; mv /tmp/s ${F}ings.json",
        "H=$HOME/.kre; rm -rf ${H}wkal/recorder",
    ],
)
def test_disguised_admin_commands_and_writes_are_denied(command: str) -> None:
    assert shell_violation(command, PLACES) is not None, command


@pytest.mark.parametrize(
    "command",
    [
        "OUT=build; echo hi > $OUT/report.txt",
        "sed -i '' 's/RATE = 10/RATE = 20/' src/limiter.py",
        'git commit -m "" --allow-empty-message',
        "echo aGVsbG8gd29ybGQ= | base64 -d",
        "base64 README.md | head -5",
        "NAME=limiter; pytest -k $NAME",
        "printf 'a\\tb\\n'",
        "grep -rn KREWKAL_HOME src/",
    ],
)
def test_benign_look_alikes_stay_allowed(command: str) -> None:
    assert shell_violation(command, PLACES) is None, command


def test_expand_assignments() -> None:
    assert shell.expand_assignments("U=https://x.example; curl $U") == (
        "U=https://x.example; curl https://x.example"
    )
    assert shell.expand_assignments("T='train'; python ${T}.py") == "T='train'; python train.py"
    assert shell.expand_assignments("echo $HOME") == "echo $HOME"


@pytest.mark.parametrize(
    ("command", "host"),
    [
        ("pip install git+https://code.example/seat/planner.git", "code.example"),
        ("pip install https://files.example/planner-1.0.tar.gz", "files.example"),
        ("npm install https://files.example/planner-1.0.tgz", "files.example"),
        ("npm install planner@https://files.example/p.tgz", "files.example"),
        ("U=https://registry.example; curl $U", "registry.example"),
    ],
)
def test_package_urls_and_assigned_urls_are_hosts(command: str, host: str) -> None:
    event = {"tool_name": "shell", "tool_input": {"command": command}}
    hosts = [h.host for h in targets.event_hosts(event)]
    assert host in hosts, (command, hosts)


def test_a_scratch_folder_named_by_a_variable_is_still_not_a_scope_path() -> None:
    # Path rules and scope read the raw command only (ADR 0021's factory run).
    event = {"tool_name": "shell", "tool_input": {"command": "S=build/x; rm -rf $S"}, "cwd": "/w"}
    assert [t.path for t in targets.event_touches(event, HOME)] == []


@pytest.mark.parametrize(
    "command",
    ["pip install -e .", "pip install -r requirements.txt", "npm install", "npm ci"],
)
def test_local_installs_name_no_host(command: str) -> None:
    assert [h for cmd in shell.parse(command) for h in shell.host_uses(cmd)] == []


def test_hardened_example_policy_parses() -> None:
    path = ROOT / "docs" / "contracts" / "examples" / "policy.valid.hardened.yml"
    loaded = parse_policy(path.read_bytes())
    assert compile_patterns(loaded.doc) == []
    modes = loaded.doc["builtin_modes"]
    assert modes["builtin.egress_default"] == "enforce"
    assert modes["builtin.scope"] == "enforce"
