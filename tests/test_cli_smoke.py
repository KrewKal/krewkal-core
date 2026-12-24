"""Smoke tests for the krewkal command."""

from __future__ import annotations

import subprocess
import sys

import pytest

from krewkal.cli.main import main


def test_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "usage: krewkal" in out
    assert "multi-agent coding workflows" in out


def test_help_marks_planned_and_preview_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "Planned, not built (docs/contracts/cli.md): alerts, export, console, recorder." in out
    assert "Preview: box, judge and drift rules." in out
    assert "Strands Box (a preview)" in out
    assert "local decider (a preview)" in out
    # A fresh install still blocks attacks on KrewKal itself; never claim "records only".
    assert "records only" not in out
    assert "self-protection is always on" in out
    assert "Kiro CLI fails open" in out
    for planned in ("alerts", "export", "console", "recorder"):
        assert main([planned]) == 2  # not a command: the parser refuses it
        assert "invalid choice" in capsys.readouterr().err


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
