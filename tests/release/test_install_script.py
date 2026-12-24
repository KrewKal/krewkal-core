"""release/install.sh and release/stamp-install.sh, run with `sh` against stand-in tools.

A stand-in `uv` logs its arguments and creates the `krewkal` command; a stand-in `curl`
serves files from a local folder by name, or fails as a missing download would. On
Linux CI `sh` is dash, so the scripts are also checked as plain POSIX sh there.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
INSTALL = ROOT / "release" / "install.sh"
STAMP = ROOT / "release" / "stamp-install.sh"
SH = "/bin/sh"  # dash on Debian and Ubuntu, so the scripts are checked as POSIX sh
SHELLCHECK = shutil.which("shellcheck")
GIT_MAIN = "git+https://github.com/KrewKal/krewkal-core"
WHEEL_NAME = "krewkal-0.1.0-py3-none-any.whl"

FAKE_UV = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG"
if [ "$1 $2" = "tool dir" ]; then
  printf '%s\\n' "$FAKE_BIN"
  exit 0
fi
if [ "$1 $2" = "tool install" ]; then
  for arg in "$@"; do last="$arg"; done
  if [ -f "$last" ]; then printf 'existed %s\\n' "$last" >> "$FAKE_LOG"; fi
  mkdir -p "$FAKE_BIN"
  printf '#!/bin/sh\\n' > "$FAKE_BIN/krewkal"
  chmod +x "$FAKE_BIN/krewkal"
fi
exit 0
"""

FAKE_CURL = """#!/bin/sh
out=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    *) url="$1"; shift ;;
  esac
done
printf 'curl %s\\n' "$url" >> "$FAKE_LOG"
name="${url##*/}"
[ -f "$FAKE_REMOTE/$name" ] || exit 22
cp "$FAKE_REMOTE/$name" "$out"
"""


@dataclass
class World:
    root: Path
    env: dict[str, str]
    log: Path
    remote: Path
    bin: Path

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def installs(self) -> list[str]:
        return [c for c in self.calls() if c.startswith("tool install")]


def _tool(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def world(tmp_path: Path) -> World:
    tools = tmp_path / "tools"
    tools.mkdir()
    _tool(tools / "uv", FAKE_UV)
    _tool(tools / "curl", FAKE_CURL)
    remote = tmp_path / "remote"
    remote.mkdir()
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    env = {
        "PATH": f"{tools}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "home"),
        "TMPDIR": str(tmp),
        "FAKE_LOG": str(tmp_path / "calls.log"),
        "FAKE_BIN": str(tmp_path / "bin"),
        "FAKE_REMOTE": str(remote),
        "KREWKAL_PYPI_FILES": "https://pypi.invalid/packages/py3/k/krewkal",
    }
    return World(tmp_path, env, tmp_path / "calls.log", remote, tmp_path / "bin")


def _sh(world: World, script: Path, *args: str, **extra: str
        ) -> subprocess.CompletedProcess[str]:  # fmt: skip
    return subprocess.run(
        [SH, str(script), *args], env={**world.env, **extra}, capture_output=True,
        text=True, check=False, timeout=60, stdin=subprocess.DEVNULL,
    )  # fmt: skip


def _wheel(where: Path, body: bytes = b"wheel bytes") -> tuple[Path, str]:
    path = where / WHEEL_NAME
    path.write_bytes(body)
    return path, hashlib.sha256(body).hexdigest()


def _stamped(world: World, sha: str) -> Path:
    out = world.root / "install-0.1.0.sh"
    proc = _sh(world, STAMP, "0.1.0", sha, str(out))
    assert proc.returncode == 0, proc.stderr
    return out


def test_scripts_parse_as_posix_sh() -> None:
    for script in (INSTALL, STAMP):
        proc = subprocess.run([SH, "-n", str(script)], capture_output=True, text=True,
                              check=False)  # fmt: skip
        assert proc.returncode == 0, proc.stderr
        assert script.read_text().startswith("#!/bin/sh\n")


@pytest.mark.skipif(SHELLCHECK is None, reason="shellcheck not installed")
def test_scripts_pass_shellcheck() -> None:
    assert SHELLCHECK is not None
    proc = subprocess.run([SHELLCHECK, "--shell=sh", str(INSTALL), str(STAMP)],
                          capture_output=True, text=True, check=False)  # fmt: skip
    assert proc.returncode == 0, proc.stdout


def test_default_installs_from_git_main_and_prints_next_steps(world: World) -> None:
    proc = _sh(world, INSTALL)
    assert proc.returncode == 0, proc.stderr
    assert world.installs() == [f"tool install --quiet --force --python 3.12 {GIT_MAIN}"]
    assert f"Installed: {world.bin}/krewkal" in proc.stdout
    assert "Next steps:" in proc.stdout
    assert "krewkal init" in proc.stdout
    assert "to your PATH" in proc.stdout


def test_next_steps_start_with_lookback(world: World) -> None:
    proc = _sh(world, INSTALL)
    assert proc.returncode == 0, proc.stderr
    after = proc.stdout.split("Next steps:\n", 1)[1]
    first_step = after.splitlines()[0].split()
    assert first_step[:2] == ["krewkal", "lookback"]


def test_local_wheel_without_checksum(world: World) -> None:
    wheel, _ = _wheel(world.root)
    proc = _sh(world, INSTALL, str(wheel))
    assert proc.returncode == 0, proc.stderr
    assert world.installs() == [f"tool install --quiet --force --python 3.12 {wheel}"]
    assert "Checksum OK" not in proc.stdout


def test_source_from_environment(world: World) -> None:
    wheel, _ = _wheel(world.root)
    proc = _sh(world, INSTALL, KREWKAL_SOURCE=str(wheel))
    assert proc.returncode == 0, proc.stderr
    assert world.installs()[0].endswith(str(wheel))


def test_local_wheel_with_matching_checksum(world: World) -> None:
    wheel, sha = _wheel(world.root)
    proc = _sh(world, INSTALL, str(wheel), KREWKAL_SHA256=sha.upper())
    assert proc.returncode == 0, proc.stderr
    assert f"Checksum OK: {WHEEL_NAME} sha256 {sha}" in proc.stdout
    assert len(world.installs()) == 1


@pytest.mark.parametrize("bad", ["0" * 64, "abc", "z" * 64, "0" * 63 + "g"])
def test_local_wheel_with_wrong_checksum_stops(world: World, bad: str) -> None:
    wheel, _ = _wheel(world.root)
    proc = _sh(world, INSTALL, str(wheel), KREWKAL_SHA256=bad)
    assert proc.returncode != 0
    assert "checksum" in proc.stderr
    assert world.installs() == []


def test_checksum_needs_a_file(world: World) -> None:
    proc = _sh(world, INSTALL, "krewkal==0.1.0", KREWKAL_SHA256="0" * 64)
    assert proc.returncode != 0
    assert "not a file" in proc.stderr
    assert world.installs() == []


def test_url_needs_a_checksum(world: World) -> None:
    proc = _sh(world, INSTALL, f"https://example.invalid/{WHEEL_NAME}")
    assert proc.returncode != 0
    assert "KREWKAL_SHA256" in proc.stderr
    assert world.installs() == []


def test_plain_http_is_refused(world: World) -> None:
    proc = _sh(world, INSTALL, f"http://example.invalid/{WHEEL_NAME}", KREWKAL_SHA256="0" * 64)
    assert proc.returncode != 0
    assert "plain http" in proc.stderr


def test_url_is_downloaded_checked_installed_and_cleaned_up(world: World) -> None:
    _, sha = _wheel(world.remote)
    proc = _sh(world, INSTALL, f"https://example.invalid/{WHEEL_NAME}", KREWKAL_SHA256=sha)
    assert proc.returncode == 0, proc.stderr
    assert "Checksum OK" in proc.stdout
    [install] = world.installs()
    installed = Path(install.rsplit(" ", 1)[1])
    assert installed.name == WHEEL_NAME
    assert f"existed {installed}" in world.calls()
    assert not installed.parent.exists(), "temporary download folder left behind"


def test_url_with_wrong_checksum_stops(world: World) -> None:
    _wheel(world.remote)
    proc = _sh(world, INSTALL, f"https://example.invalid/{WHEEL_NAME}", KREWKAL_SHA256="1" * 64)
    assert proc.returncode != 0
    assert "checksum mismatch" in proc.stderr
    assert world.installs() == []


def test_url_must_name_a_package(world: World) -> None:
    proc = _sh(world, INSTALL, "https://example.invalid/install", KREWKAL_SHA256="1" * 64)
    assert proc.returncode != 0
    assert ".whl or .tar.gz" in proc.stderr


def test_release_copy_installs_the_checked_pypi_wheel(world: World) -> None:
    _, sha = _wheel(world.remote)
    script = _stamped(world, sha)
    proc = _sh(world, script)
    assert proc.returncode == 0, proc.stderr
    assert f"curl https://pypi.invalid/packages/py3/k/krewkal/{WHEEL_NAME}" in world.calls()
    assert "Checksum OK" in proc.stdout
    [install] = world.installs()
    assert install.endswith(f"/{WHEEL_NAME}")


def test_release_copy_falls_back_to_the_git_tag_when_not_on_pypi(world: World) -> None:
    script = _stamped(world, "2" * 64)
    proc = _sh(world, script)
    assert proc.returncode == 0, proc.stderr
    assert "not on PyPI yet" in proc.stdout
    assert world.installs() == [f"tool install --quiet --force --python 3.12 {GIT_MAIN}@v0.1.0"]


def test_release_copy_never_falls_back_after_a_mismatch(world: World) -> None:
    _wheel(world.remote, b"something else")
    script = _stamped(world, "3" * 64)
    proc = _sh(world, script)
    assert proc.returncode != 0
    assert "checksum mismatch" in proc.stderr
    assert world.installs() == []


def test_stamp_changes_only_the_two_release_lines(world: World) -> None:
    sha = "ab" * 32
    stamped = _stamped(world, sha).read_text().splitlines()
    original = INSTALL.read_text().splitlines()
    changed = [(a, b) for a, b in zip(original, stamped, strict=True) if a != b]
    assert changed == [
        ('RELEASE_VERSION=""', 'RELEASE_VERSION="0.1.0"'),
        ('RELEASE_WHEEL_SHA256=""', f'RELEASE_WHEEL_SHA256="{sha}"'),
    ]


@pytest.mark.parametrize(
    ("version", "sha"),
    [
        ("0.1.0", "AB" * 32),
        ("0.1.0", "ab" * 31),
        ("0.1.0", ""),
        ('0.1.0"; rm -rf x; "', "ab" * 32),
        ("0.1/0", "ab" * 32),
        ("", "ab" * 32),
    ],
)
def test_stamp_refuses_bad_input(world: World, version: str, sha: str) -> None:
    out = world.root / "out.sh"
    proc = _sh(world, STAMP, version, sha, str(out))
    assert proc.returncode != 0
    assert not out.exists()


def test_install_script_is_not_stamped_on_main() -> None:
    lines = INSTALL.read_text().splitlines()
    assert 'RELEASE_VERSION=""' in lines
    assert 'RELEASE_WHEEL_SHA256=""' in lines
    assert os.access(INSTALL, os.R_OK)
