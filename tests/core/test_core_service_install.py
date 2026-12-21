"""The user-service installer writes into a temporary home and never runs the real
service manager: the runner is a recorder of command lines."""

from __future__ import annotations

import plistlib
import shlex
from collections.abc import Sequence
from pathlib import Path

from krewkal.core.paths import KrewkalHome
from krewkal.core.service_install import (
    LABEL,
    ServicePaths,
    install_service,
    launchd_plist,
    systemd_unit,
    uninstall_service,
)


class Commands:
    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> int:
        self.calls.append(list(argv))
        return self.code


def found(name: str) -> str:
    return f"/usr/bin/{name}"


def missing(_name: str) -> None:
    return None


def test_plist_escapes_and_parses(tmp_path: Path) -> None:
    home = KrewkalHome.resolve(tmp_path / "a&b <c>")
    data = plistlib.loads(launchd_plist(home, "/opt/kk/bin/krewkald").encode())
    assert data["Label"] == LABEL
    assert data["ProgramArguments"] == [
        "/opt/kk/bin/krewkald",
        "--foreground",
        "--home",
        str(home.root),
    ]
    assert data["KeepAlive"] is True
    assert data["Umask"] == 0o077


def test_unit_quotes_paths(tmp_path: Path) -> None:
    home = KrewkalHome.resolve(tmp_path / "with space")
    text = systemd_unit(home, "/opt/kk/bin/krewkald")
    line = next(x for x in text.splitlines() if x.startswith("ExecStart="))
    assert shlex.split(line.removeprefix("ExecStart="))[-1] == str(home.root)
    assert "UMask=0077" in text


def test_install_and_uninstall_macos(tmp_path: Path) -> None:
    home = KrewkalHome.resolve(tmp_path / "kh")
    commands = Commands()
    status = install_service(
        home,
        user_home=tmp_path,
        platform="darwin",
        runner=commands,
        which=found,
        executable="/opt/kk/bin/krewkald",
    )
    assert status == "launchd"
    plist = ServicePaths(tmp_path).launch_agent
    assert plist.is_file()
    assert plist.stat().st_mode & 0o777 == 0o644
    assert [c[:2] for c in commands.calls] == [["launchctl", "bootout"], ["launchctl", "bootstrap"]]
    assert uninstall_service(user_home=tmp_path, platform="darwin", runner=commands, which=found)
    assert not plist.exists()


def test_install_linux_and_failures(tmp_path: Path) -> None:
    home = KrewkalHome.resolve(tmp_path / "kh")
    commands = Commands(code=1)
    status = install_service(
        home,
        user_home=tmp_path,
        platform="linux",
        runner=commands,
        which=found,
        executable="/opt/kk/bin/krewkald",
    )
    assert status == "systemd (enable failed)"
    assert ServicePaths(tmp_path).systemd_unit.is_file()
    assert commands.calls[-1] == ["systemctl", "--user", "enable", "--now", "krewkald.service"]
    assert (
        uninstall_service(user_home=tmp_path, platform="linux", runner=commands, which=found)
        == "removed"
    )
    assert install_service(home, user_home=tmp_path, platform="linux", which=missing) == (
        "not available (no systemctl)"
    )
    assert install_service(home, user_home=tmp_path, platform="darwin", which=missing) == (
        "not available (no launchctl)"
    )
    assert install_service(home, user_home=tmp_path, platform="win32") == "unsupported platform"


def test_install_never_raises(tmp_path: Path) -> None:
    blocker = tmp_path / "Library"
    blocker.write_text("a file where a directory should be")
    status = install_service(
        KrewkalHome.resolve(tmp_path / "kh"),
        user_home=tmp_path,
        platform="darwin",
        runner=Commands(),
        which=found,
        executable="/x/krewkald",
    )
    assert status.startswith("not available")
