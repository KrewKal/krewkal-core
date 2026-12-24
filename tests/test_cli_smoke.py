"""Smoke tests for the krewkal command."""

from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from krewkal.cli.commands import build_parser
from krewkal.cli.main import main


def test_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "usage: krewkal" in out
    assert "multi-agent coding workflows" in out


def test_no_args_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "usage: krewkal" in capsys.readouterr().out


def test_module_entry_point() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "krewkal", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "usage: krewkal" in result.stdout


def test_all_subpackages_import() -> None:
    import importlib

    for name in (
        "core",
        "policy",
        "board",
        "recorder",
        "guard",
        "judge",
        "connectors",
        "mcp",
        "cli",
        "console",
        "integrations",
    ):
        module = importlib.import_module(f"krewkal.{name}")
        assert module.__doc__


# -- first run (P0-8): a fresh, long HOME before init ----------------------------------

#: Commands a bare run would really do something with: start the daemon or a service,
#: serve stdio, or launch Box. They still get the --help check.
NOT_RUN_BARE = frozenset(
    {
        ("init",),
        ("mcp",),
        ("judge", "decider", "install"),
        ("judge", "decider", "serve"),
        ("box", "run"),
    }
)
#: cli.md section 1.
DOCUMENTED_EXIT_CODES = frozenset({0, 1, 2, 3, 4, 5, 6, 7})
NOT_INITIALISED = "not initialised: run 'krewkal init'"


def _subcommands() -> list[tuple[str, ...]]:
    found: list[tuple[str, ...]] = []

    def walk(parser: argparse.ArgumentParser, prefix: tuple[str, ...]) -> None:
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    found.append((*prefix, name))
                    walk(sub, (*prefix, name))

    walk(build_parser(), ())
    return found


@pytest.fixture
def fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A 120-character HOME with nothing in it, no KREWKAL_HOME, no agent tools on PATH."""
    base = Path(tempfile.mkdtemp(prefix="kkfr", dir="/tmp"))
    prefix = str(base / "u") + "/"
    home = Path(prefix + "h" * (120 - len(prefix)))
    home.mkdir(parents=True, mode=0o700)
    workspace = base / "ws"
    workspace.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    for name in ("KREWKAL_HOME", "KREWKAL_TEST_PRESENCE", "XDG_RUNTIME_DIR", "KIROCREW_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(workspace)
    yield home
    shutil.rmtree(base, ignore_errors=True)


def test_every_subcommand_bare_and_help_has_no_traceback(
    fresh: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert len(str(fresh)) == 120
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"")))
    commands = _subcommands()
    assert len(commands) > 40
    for command in commands:
        runs = [[*command, "--help"]]
        if command not in NOT_RUN_BARE:
            runs.append(list(command))
        for argv in runs:
            try:
                code = main(argv)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 0
            captured = capsys.readouterr()
            text = captured.out + captured.err
            assert "Traceback" not in text, (argv, text)
            assert "unexpected error" not in text, (argv, text)
            assert code in DOCUMENTED_EXIT_CODES, (argv, code, text)
            if argv[-1] == "--help":
                assert code == 0, (argv, text)


def test_doctor_before_init_is_one_line_and_exit_7(
    fresh: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for _ in range(10):
        assert main(["doctor"]) == 7
        out = capsys.readouterr()
        assert out.out == NOT_INITIALISED + "\n"
        assert "fail" not in out.out + out.err
    assert main(["--json", "doctor"]) == 7
    report = json.loads(capsys.readouterr().out)
    assert report["initialised"] is False
    assert [c["status"] for c in report["checks"]] == ["info"]
    assert report["tools"] == []


def test_doctor_before_init_in_a_new_process(fresh: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "krewkal", "doctor"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 7
    assert proc.stdout == NOT_INITIALISED + "\n"
    assert proc.stderr == ""


def test_daemon_commands_before_init_say_run_init(
    fresh: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run", "status"]) == 7
    assert NOT_INITIALISED in capsys.readouterr().err
    assert main(["--json", "policy", "status"]) == 7
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "not_initialised"


def test_policy_check_without_a_policy_is_one_sentence(
    fresh: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["policy", "check"]) == 1
    err = capsys.readouterr().err.strip()
    assert len(err.splitlines()) == 1
    assert err.startswith("krewkal: No policy file at ")
    assert "krewkal init" in err
    assert "FileNotFoundError" not in err
    assert main(["policy", "check", "missing.yml"]) == 1
    assert "No policy file at missing.yml; pass the file to check." in capsys.readouterr().err


def test_unexpected_error_is_one_line_unless_debug(
    fresh: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> int:
        raise ValueError("something odd")

    monkeypatch.setattr("krewkal.cli.commands.cmd_verify", broken)
    assert main(["verify"]) == 1
    assert capsys.readouterr().err == (
        "krewkal: unexpected error: ValueError: something odd; run with --debug for details\n"
    )
    with pytest.raises(ValueError, match="something odd"):
        main(["verify", "--debug"])
