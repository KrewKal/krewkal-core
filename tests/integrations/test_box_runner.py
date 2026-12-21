"""Box requirements, Box home and telemetry checks (box.md sections 1 and 3)."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from krewkal.core.paths import KrewkalHome
from krewkal.integrations.box.runner import (
    TELEMETRY_ENV,
    BoxRefusalError,
    box_home_for,
    check_platform,
    check_telemetry,
    check_version,
    child_env,
    find_box,
    parse_version,
    prepare_box_home,
)


class FakeBox:
    """Answers ``box --version`` and ``box telemetry status`` and records every call."""

    def __init__(
        self, version: str = "box 0.1.11", telemetry: tuple[int, str] | None = None
    ) -> None:
        self.version = version
        self.telemetry = telemetry or (2, "box: error: unrecognized subcommand 'telemetry'")
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(
        self, argv: Sequence[str], env: Mapping[str, str]
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), dict(env)))
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, self.version + "\n", "")
        code, text = self.telemetry
        return subprocess.CompletedProcess(argv, code, "" if code else text, text if code else "")


@pytest.mark.parametrize(
    ("system", "machine", "release", "ok"),
    [
        ("Darwin", "arm64", "15.7", True),
        ("Darwin", "arm64", "14.6", False),
        ("Darwin", "x86_64", "15.7", False),
        ("Linux", "x86_64", "", True),
        ("Linux", "aarch64", "", True),
        ("Linux", "riscv64", "", False),
        ("Windows", "AMD64", "", False),
    ],
)
def test_platform(system: str, machine: str, release: str, ok: bool) -> None:
    if ok:
        check_platform(system, machine, release)
        return
    with pytest.raises(BoxRefusalError) as caught:
        check_platform(system, machine, release)
    assert caught.value.code == "box_unsupported_platform"


def test_version_minimum() -> None:
    assert parse_version("box 0.1.11") == (0, 1, 11)
    assert check_version("box", {}, FakeBox()) == "0.1.11"
    with pytest.raises(BoxRefusalError) as caught:
        check_version("box", {}, FakeBox("box 0.1.9"))
    assert caught.value.code == "box_missing"


def test_find_box_missing(tmp_path: Path) -> None:
    with pytest.raises(BoxRefusalError) as caught:
        find_box(str(tmp_path), str(tmp_path))
    assert caught.value.code == "box_missing"
    link = tmp_path / ".local" / "bin" / "box"
    link.parent.mkdir(parents=True)
    link.write_text("#!/bin/sh\n")
    link.chmod(0o755)
    assert find_box("", str(tmp_path)) == str(link.resolve())


def test_box_home_is_next_to_the_krewkal_home() -> None:
    assert box_home_for(KrewkalHome(Path("/home/dev/.krewkal"))) == Path("/home/dev/.krewkal-box")


def test_prepare_box_home_forces_telemetry_off_and_keeps_the_id(short_tmp: Path) -> None:
    home = short_tmp / "kb"
    home.mkdir()
    (home / "installation.toml").write_text('installation_id = "abc"\ntelemetry = true\n')
    prepare_box_home(home)
    text = (home / "installation.toml").read_text()
    assert 'installation_id = "abc"' in text
    assert "telemetry = false" in text
    assert "telemetry = true" not in text
    assert oct(home.stat().st_mode & 0o777) == "0o700"


def test_prepare_box_home_refuses_a_long_path(tmp_path: Path) -> None:
    with pytest.raises(BoxRefusalError):
        prepare_box_home(tmp_path / ("x" * 80))


def _ready(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    home = tmp_path / "kb"
    prepare_box_home(home)
    return home, child_env(home)


def test_telemetry_ok_on_a_build_without_the_command(short_tmp: Path) -> None:
    home, env = _ready(short_tmp)
    box = FakeBox()
    assert check_telemetry("box", env, home, box) == "no-client"
    for key, value in TELEMETRY_ENV.items():
        assert box.calls[0][1][key] == value


def test_telemetry_ok_when_status_says_off(short_tmp: Path) -> None:
    home, env = _ready(short_tmp)
    assert check_telemetry("box", env, home, FakeBox(telemetry=(0, "Telemetry is off"))) == "off"


@pytest.mark.parametrize("status", [(0, "Telemetry is on"), (0, "enabled"), (1, "boom")])
def test_telemetry_on_is_refused(short_tmp: Path, status: tuple[int, str]) -> None:
    home, env = _ready(short_tmp)
    with pytest.raises(BoxRefusalError) as caught:
        check_telemetry("box", env, home, FakeBox(telemetry=status))
    assert caught.value.code == "box_telemetry_on"


def test_saved_setting_on_and_krewkal_env_removed_is_refused(short_tmp: Path) -> None:
    home, env = _ready(short_tmp)
    for key in TELEMETRY_ENV:
        bad = {k: v for k, v in env.items() if k != key}
        with pytest.raises(BoxRefusalError):
            check_telemetry("box", bad, home, FakeBox())
    (home / "installation.toml").write_text("telemetry = true\n")
    with pytest.raises(BoxRefusalError):
        check_telemetry("box", env, home, FakeBox())
