"""Which presence helpers a build accepts: dev, signed, pre-release, unconfigured (ADR 0032).

No real signing happens here. A stand-in ``codesign`` answers ``--verify`` and accepts a
``-R`` requirement only when it names the team the stand-in was "signed" by, so the
signed path's team check is exercised without an Apple certificate.
"""

from __future__ import annotations

import hashlib
import json
import stat
import sys
from pathlib import Path

import pytest

from krewkal.cli import commands
from krewkal.core.paths import KrewkalHome
from krewkal.core.presence import macos_auth
from krewkal.core.presence.macos_auth import (
    PRERELEASE_LABEL,
    MacOSProvider,
    file_sha256,
    prerelease_pin,
    signature_state,
    team_requirement,
)

TEAM = "ABCDE12345"
OTHER_TEAM = "ZYXWV98765"


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="ascii")
    path.chmod(stat.S_IRWXU)
    return path


def _helper(tmp: Path, word: str = "ok") -> Path:
    return _script(tmp / "krewkal-presence", f"cat >/dev/null; echo {word}")


def _codesign(tmp: Path, *, signed_by: str | None, valid: bool = True) -> Path:
    """A stand-in codesign: logs its arguments; ``-R`` passes only for ``signed_by``."""
    log = tmp / "codesign.log"
    accept = f"*'subject.OU] = \"{signed_by}\"'*) exit 0 ;;" if signed_by else ""
    return _script(
        tmp / "codesign",
        f"""printf '%s\\n' "$*" >> '{log}'
[ {"0" if valid else "1"} -eq 0 ] || exit 1
req=""
while [ "$#" -gt 0 ]; do
  case "$1" in -R) req="$2"; shift 2 ;; *) shift ;; esac
done
[ -z "$req" ] && exit 0
case "$req" in {accept} *) exit 3 ;; esac""",
    )


def _provider(helper: Path, **kwargs: object) -> MacOSProvider:
    provider = MacOSProvider(helper=helper, require_gui=False, **kwargs)  # type: ignore[arg-type]
    provider.pin()
    return provider


def _manifest(tmp: Path, **fields: object) -> Path:
    data: dict[str, object] = {
        "mode": "prerelease",
        "sha256": "ab" * 32,
        "source_sha256": hashlib.sha256(macos_auth.helper_source()).hexdigest(),
    }
    data.update(fields)
    path = tmp / "helper.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# -- pre-release: the hash-pinned helper -----------------------------------------------


def test_prerelease_accepts_the_pinned_hash(tmp_path: Path) -> None:
    helper = _helper(tmp_path)
    provider = _provider(
        helper, dev_build=False, team_id=None, prerelease_sha256=file_sha256(helper)
    )
    assert provider.trust_mode == "prerelease"
    assert provider.unavailable_reason(None) is None
    assert provider.trust_note().startswith(PRERELEASE_LABEL)
    assert PRERELEASE_LABEL == "pre-release: unsigned helper, hash-pinned"


def test_prerelease_refuses_any_other_unsigned_helper(tmp_path: Path) -> None:
    helper = _helper(tmp_path)
    pinned = file_sha256(helper)
    helper.write_bytes(helper.read_bytes() + b"# another build\n")
    provider = _provider(helper, dev_build=False, team_id=None, prerelease_sha256=pinned)
    reason = provider.unavailable_reason(None) or ""
    assert "refused" in reason
    assert "hash-pinned" in reason


def test_prerelease_pin_reads_only_a_well_formed_manifest(tmp_path: Path) -> None:
    assert prerelease_pin(_manifest(tmp_path)) == "ab" * 32
    assert prerelease_pin(_manifest(tmp_path, mode="signed")) is None
    assert prerelease_pin(_manifest(tmp_path, sha256="AB" * 32)) is None
    assert prerelease_pin(_manifest(tmp_path, sha256="ab" * 31)) is None
    # A helper built from other Swift source is not the one this package pins.
    assert prerelease_pin(_manifest(tmp_path, source_sha256="cd" * 32)) is None
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    assert prerelease_pin(tmp_path / "broken.json") is None
    assert prerelease_pin(tmp_path / "missing.json") is None


def test_a_source_checkout_has_no_pin_and_no_bundled_helper() -> None:
    assert macos_auth.bundled_helper() is None
    assert prerelease_pin() is None


# -- signed: the Developer ID team -----------------------------------------------------


def test_signed_path_accepts_the_release_team(tmp_path: Path) -> None:
    helper = _helper(tmp_path)
    codesign = _codesign(tmp_path, signed_by=TEAM)
    provider = _provider(helper, dev_build=False, team_id=TEAM, codesign=str(codesign))
    assert provider.trust_mode == "signed"
    assert provider.unavailable_reason(None) is None
    log = (tmp_path / "codesign.log").read_text()
    assert f'certificate leaf[subject.OU] = "{TEAM}"' in log


def test_signed_path_refuses_another_team_and_unsigned(tmp_path: Path) -> None:
    helper = _helper(tmp_path)
    other = _codesign(tmp_path, signed_by=OTHER_TEAM)
    provider = _provider(helper, dev_build=False, team_id=TEAM, codesign=str(other))
    assert provider.unavailable_reason(None) == (
        "presence helper signature rejected: signed by a different team"
    )
    unsigned = _codesign(tmp_path, signed_by=None, valid=False)
    provider = _provider(helper, dev_build=False, team_id=TEAM, codesign=str(unsigned))
    assert provider.unavailable_reason(None) == (
        "presence helper signature rejected: unsigned or invalid signature"
    )


def test_a_set_team_closes_the_prerelease_path(tmp_path: Path) -> None:
    helper = _helper(tmp_path)
    codesign = _codesign(tmp_path, signed_by=None)
    provider = _provider(
        helper,
        dev_build=False,
        team_id=TEAM,
        prerelease_sha256=file_sha256(helper),
        codesign=str(codesign),
    )
    assert provider.trust_mode == "signed"
    assert "signature rejected" in (provider.unavailable_reason(None) or "")


def test_team_requirement_names_developer_id_and_the_team() -> None:
    req = team_requirement(TEAM)
    assert req.startswith("=anchor apple generic")
    assert "certificate 1[field.1.2.840.113635.100.6.2.6] exists" in req
    assert "certificate leaf[field.1.2.840.113635.100.6.1.13] exists" in req
    assert req.endswith(f'certificate leaf[subject.OU] = "{TEAM}"')
    for bad in ("abcde12345", "ABCDE1234", 'ABCDE1234"', "ABCDE12345 or true"):
        with pytest.raises(ValueError, match="team id"):
            team_requirement(bad)


def test_malformed_team_id_refuses(tmp_path: Path) -> None:
    helper = _helper(tmp_path)
    codesign = _codesign(tmp_path, signed_by=TEAM)
    state = signature_state(helper, team_id="not-a-team", codesign=str(codesign))
    assert (state.valid, state.team_signed) == (True, False)


# -- dev and unconfigured: unchanged -----------------------------------------------------


def test_dev_build_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macos_auth, "__version__", "0.1.0.dev3")
    assert macos_auth.is_dev_build()
    monkeypatch.setattr(macos_auth, "__version__", "0.1.0rc1")
    assert not macos_auth.is_dev_build()
    helper = _helper(tmp_path)
    unsigned = _codesign(tmp_path, signed_by=None, valid=False)
    # Unsigned, with a pin for some other hash: a development build still accepts it.
    provider = _provider(
        helper, dev_build=True, team_id=None, prerelease_sha256="00" * 32, codesign=str(unsigned)
    )
    assert provider.trust_mode == "dev"
    assert provider.unavailable_reason(None) is None
    assert provider.trust_note() == "development build: unsigned helper accepted"
    # The start-time hash pin still applies to a development build.
    helper.write_bytes(helper.read_bytes() + b"\n")
    assert provider.unavailable_reason(None) == "presence helper changed since the daemon started"


def test_release_with_no_team_and_no_pin_refuses_every_helper(tmp_path: Path) -> None:
    helper = _helper(tmp_path)
    adhoc = _codesign(tmp_path, signed_by=None)
    provider = _provider(
        helper, dev_build=False, team_id=None, prerelease_sha256=None, codesign=str(adhoc)
    )
    assert provider.trust_mode == "unconfigured"
    assert "signature rejected" in (provider.unavailable_reason(None) or "")
    assert "every helper refused" in provider.trust_note()


# -- installing the helper -------------------------------------------------------------


def test_release_installs_the_bundled_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    bundled = _helper(pkg)
    monkeypatch.setattr(macos_auth, "bundled_helper", lambda: bundled)

    def no_build(*_args: object, **_kwargs: object) -> Path:
        raise AssertionError("a release with a bundled helper must not compile one")

    monkeypatch.setattr(macos_auth, "build_helper", no_build)
    dest = tmp_path / "home" / "bin" / "krewkal-presence"
    assert macos_auth.ensure_helper(dest, dev_build=False) == dest
    assert file_sha256(dest) == file_sha256(bundled)
    assert stat.S_IMODE(dest.stat().st_mode) == 0o700
    # A changed copy is put back on the next start.
    dest.write_bytes(b"tampered")
    macos_auth.ensure_helper(dest, dev_build=False)
    assert file_sha256(dest) == file_sha256(bundled)


def test_dev_build_compiles_even_with_a_bundled_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundled = _helper(tmp_path)
    monkeypatch.setattr(macos_auth, "bundled_helper", lambda: bundled)
    built: list[Path] = []

    def fake_build(dest: Path, **_kwargs: object) -> Path:
        built.append(dest)
        return dest

    monkeypatch.setattr(macos_auth, "build_helper", fake_build)
    dest = tmp_path / "bin" / "krewkal-presence"
    macos_auth.ensure_helper(dest, dev_build=True)
    assert built == [dest]


# -- what doctor and init say ----------------------------------------------------------


def _short_home(tmp_path: Path) -> KrewkalHome:
    root = tmp_path / "kk"
    root.mkdir(mode=0o700)
    return KrewkalHome(root)


def test_doctor_and_init_say_prerelease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = _helper(tmp_path)
    provider = _provider(
        helper, dev_build=False, team_id=None, prerelease_sha256=file_sha256(helper)
    )
    monkeypatch.delenv("KREWKAL_TEST_PRESENCE", raising=False)
    monkeypatch.setattr(commands, "platform_provider", lambda _root: provider)
    monkeypatch.setattr(sys, "platform", "darwin")
    home = _short_home(tmp_path)
    checks = {c["check"]: c for c in commands.doctor_checks(home)}
    assert checks["presence helper"]["status"] == "warn"
    assert checks["presence helper"]["detail"].startswith(PRERELEASE_LABEL)
    note = commands._presence_helper_note(home)
    assert note is not None
    assert note.startswith(PRERELEASE_LABEL)


def test_doctor_is_quiet_about_a_signed_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = _helper(tmp_path)
    codesign = _codesign(tmp_path, signed_by=TEAM)
    provider = _provider(helper, dev_build=False, team_id=TEAM, codesign=str(codesign))
    monkeypatch.delenv("KREWKAL_TEST_PRESENCE", raising=False)
    monkeypatch.setattr(commands, "platform_provider", lambda _root: provider)
    monkeypatch.setattr(sys, "platform", "darwin")
    home = _short_home(tmp_path)
    checks = {c["check"]: c for c in commands.doctor_checks(home)}
    assert "presence helper" not in checks
    assert commands._presence_helper_note(home) is None
