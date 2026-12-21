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
