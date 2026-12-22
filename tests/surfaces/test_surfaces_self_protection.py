"""Agents cannot change notification or status line settings through a shell.

``statusline install|remove`` and ``notify on|off|set`` need presence in the daemon anyway;
the self-protection rule refuses them earlier, by name, like other admin commands. The
status line itself and ``notify status|test`` are not admin commands.
"""

from __future__ import annotations

import pytest

from krewkal.policy.self_protection import admin_command


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ("krewkal statusline install", "statusline install"),
        ("krewkal statusline remove --home /x", "statusline remove"),
        ("krewkal notify on --lessons on", "notify on"),
        ("krewkal notify off", "notify off"),
        ("krewkal --json notify set --quiet-hours none", "notify set"),
        ("krewkal statusline", None),
        ("krewkal statusline install --print", "statusline install"),
        ("krewkal notify status", None),
        ("krewkal notify test", None),
    ],
)
def test_admin_names(command: str, name: str | None) -> None:
    assert admin_command(command) == name
