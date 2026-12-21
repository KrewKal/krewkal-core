"""Human-presence service, test-mode guard rails and the Linux and macOS mechanisms."""

from __future__ import annotations

import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from krewkal.core.errors import ApiError
from krewkal.core.presence import service as presence_service
from krewkal.core.presence.actions import PRESENCE_ACTIONS, Action
from krewkal.core.presence.linux_auth import (
    PolkitProvider,
    SudoProvider,
    controlling_tty,
    packaged_policy,
    polkit_policy_xml,
)
from krewkal.core.presence.request import MAX_REASON_CHARS, PresenceRequest
from krewkal.core.presence.results import Result
from krewkal.core.presence.service import MemorySink, PresenceService, SeamChecker
from krewkal.core.presence.testmode import MARKER_NAME, scripted_result, write_marker
from tests.presence.presence_helpers import Env


def _request(action: Action = Action.RUN_RESUME, target: str = "run_x") -> PresenceRequest:
    return PresenceRequest(
        action=action, target=target, params={"run_id": target}, client_kind="cli", peer_pid=42
    )


class FakeTime:
    """Monotonic seconds the test controls."""

    def __init__(self) -> None:
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value


def _service(env: Env, clock: FakeTime | None = None) -> tuple[PresenceService, MemorySink]:
    sink = MemorySink()
    svc = PresenceService(home=env.kk_home.root, records=sink, clock=clock or FakeTime())
    return svc, sink


def test_ok_grant_is_single_use_and_replay_prompts_again(env: Env) -> None:
    svc, sink = _service(env)
    grant = svc.require(_request())
    svc.consume(grant)
    with pytest.raises(ApiError) as exc:
        svc.consume(grant)
    assert exc.value.code == "presence_failed"
    svc.consume(svc.require(_request()))
    checked = sink.of_type("presence.checked")
    assert [r["attrs"]["result"] for r in checked] == ["ok", "ok"]
    assert checked[0]["attrs"]["method"] == "test"
    assert checked[0]["attrs"]["self_approval"] is True


def test_grant_expires_after_sixty_seconds(env: Env) -> None:
    clock = FakeTime()
    svc, _ = _service(env, clock)
    grant = svc.require(_request())
    clock.value += 61
    with pytest.raises(ApiError):
        svc.consume(grant)


@pytest.mark.parametrize(
    ("scripted", "code"),
    [
        ("cancelled", "presence_failed"),
        ("failed", "presence_failed"),
        ("timeout", "presence_failed"),
        ("unavailable", "presence_required"),
    ],
)
def test_non_ok_results_raise_and_record(
    env: Env, monkeypatch: pytest.MonkeyPatch, scripted: str, code: str
) -> None:
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", scripted)
    svc, sink = _service(env)
    with pytest.raises(ApiError) as exc:
        svc.require(_request())
    assert exc.value.code == code
    record = sink.of_type("presence.checked")[-1]
    assert record["attrs"]["result"] == scripted
    assert record["attrs"]["request_sha256"].startswith("sha256:")


def test_no_mechanism_is_presence_required(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KREWKAL_TEST_PRESENCE")
    svc, sink = _service(env)
    with pytest.raises(ApiError) as exc:
        svc.require(_request())
    assert exc.value.code == "presence_required"
    assert sink.of_type("presence.checked")[0]["attrs"]["result"] == "unavailable"


def test_records_never_hold_prompt_text(env: Env) -> None:
    svc, sink = _service(env)
    request = PresenceRequest(
        action=Action.RUN_START,
        target="tasks/secret-plan.md",
        params={},
        facts=(("Task", "Very distinctive title words"),),
    )
    svc.require(request)
    flat = repr(sink.records)
    assert "distinctive" not in flat
    assert request.summary() not in flat


def test_prompt_rate_limit(env: Env) -> None:
    clock = FakeTime()
    svc, sink = _service(env, clock)
    for _ in range(presence_service.RATE_LIMIT_PROMPTS):
        svc.require(_request())
    with pytest.raises(ApiError) as exc:
        svc.require(_request())
    assert exc.value.code == "presence_failed"
    assert sink.of_type("presence.checked")[-1]["attrs"]["rate_limited"] is True
    clock.value += presence_service.RATE_LIMIT_WINDOW_S + 1
    svc.require(_request())


def test_summary_is_ascii_bounded_and_names_the_request() -> None:
    request = PresenceRequest(
        action=Action.APPROVE,
        target="apr_\u0456x",
        params={"a": 1},
        facts=(("Input", "x" * 5000), ("Note", "line\nbreak\u202e")),
        client_kind="cli",
        peer_pid=7,
    )
    text = request.summary()
    assert text.isascii()
    assert len(text) <= MAX_REASON_CHARS
    assert "approve a blocked tool call" in text
    assert request.request_sha256[7:19] in text
    assert "pid 7" in text
    assert "\n" not in text


def test_every_action_has_a_label_and_polkit_id() -> None:
    for action in PRESENCE_ACTIONS:
        assert action.label.isascii()
        assert re.fullmatch(r"dev\.krewkal\.presence\.[a-z-]+", action.polkit_id)


# -- test mode can only apply to a temporary home ----------------------------------------


def test_scripted_result_when_every_rule_holds(env: Env) -> None:
    assert scripted_result(env.kk_home.root) is Result.OK


def test_scripted_result_needs_the_variable(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "yes")
    assert scripted_result(env.kk_home.root) is None
    monkeypatch.delenv("KREWKAL_TEST_PRESENCE")
    assert scripted_result(env.kk_home.root) is None


def test_scripted_result_needs_the_marker(env: Env) -> None:
    marker = env.home / MARKER_NAME
    marker.unlink()
    assert scripted_result(env.kk_home.root) is None
    marker.write_text("0" * 64 + "\n")
    marker.chmod(0o600)
    assert scripted_result(env.kk_home.root) is None
    write_marker(env.home, env.kk_home.root)
    marker.chmod(0o644)
    assert scripted_result(env.kk_home.root) is None


def test_scripted_result_refuses_the_real_home(env: Env) -> None:
    real_home = pwd.getpwuid(os.getuid()).pw_dir
    fake = {"KREWKAL_TEST_PRESENCE": "ok", "HOME": real_home}
    assert scripted_result(Path(real_home) / ".krewkal", fake) is None
    assert scripted_result(env.kk_home.root, fake) is None


def test_scripted_result_refuses_a_home_outside_temp_or_home(env: Env) -> None:
    other = env.base / "elsewhere"
    other.mkdir()
    assert scripted_result(other) is None


def test_marker_is_bound_to_one_home(env: Env) -> None:
    second = env.home / "second"
    second.mkdir(mode=0o700)
    assert scripted_result(second) is None


def test_cli_never_takes_y_on_stdin(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.presence.presence_helpers import make_daemon, run_cli, serving, write_task

    monkeypatch.delenv("KREWKAL_TEST_PRESENCE")
    task = write_task(env)
    with serving(make_daemon(env), env.workspace):
        proc = run_cli(env, ["run", "start", task], stdin="y\nyes\n")
        assert proc.returncode == 4, proc.stderr
        proc = run_cli(
            env, ["run", "start", task], stdin="y\n", KREWKAL_TEST_PRESENCE="ok", APPROVE="y"
        )
        # The daemon's environment decides, not the CLI's: still no mechanism.
        assert proc.returncode == 4, proc.stderr
        assert not list(env.kk_home.runs_dir.glob("run_*"))


# -- core seam adapter --------------------------------------------------------------------


class _SeamRequest:
    action = "run_resume"
    summary = "KrewKal: resume a paused run."
    request_sha256 = "sha256:" + "a" * 64
    client_kind = "cli"
    peer_pid = None


def test_seam_checker_returns_the_callers_result_type(env: Env) -> None:
    checker = SeamChecker(home=env.kk_home.root, result_type=str)
    assert checker.method == "test"
    assert checker.check(_SeamRequest()) == "ok"


def test_seam_checker_without_mechanism_is_unavailable(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KREWKAL_TEST_PRESENCE")
    checker = SeamChecker(home=env.kk_home.root)
    assert checker.method == "none"
    assert checker.check(_SeamRequest()) is Result.UNAVAILABLE


# -- Linux: polkit action file and pkcheck mapping ---------------------------------------


def test_packaged_polkit_file_matches_generator() -> None:
    assert packaged_policy() == polkit_policy_xml()


def test_polkit_file_uses_auth_self_for_every_setting() -> None:
    xml = packaged_policy()
    for action in Action:
        block = xml.split(f'<action id="{action.polkit_id}">', 1)[1].split("</action>", 1)[0]
        for setting in ("allow_any", "allow_inactive", "allow_active"):
            assert f"<{setting}>auth_self</{setting}>" in block
    assert "auth_self_keep" not in xml
    assert ">yes<" not in xml


def _script(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="ascii")
    path.chmod(stat.S_IRWXU)
    return str(path)


def _pkaction(tmp: Path, setting: str = "auth_self") -> str:
    return _script(
        tmp / "pkaction",
        f'echo "  implicit any: {setting}"; echo "  implicit inactive: {setting}"; '
        f'echo "  implicit active: {setting}"',
    )


@pytest.mark.parametrize(
    ("code", "result"),
    [(0, Result.OK), (1, Result.FAILED), (2, Result.UNAVAILABLE), (3, Result.CANCELLED)],
)
def test_pkcheck_exit_codes(env: Env, code: int, result: Result) -> None:
    pkcheck = _script(env.base / "pkcheck", f"exit {code}")
    provider = PolkitProvider(pkcheck=pkcheck, pkaction=_pkaction(env.base))
    request = _request()
    assert provider.unavailable_reason(request) is None
    assert provider.check(request, "reason", 5) is result


def test_polkit_refuses_weakened_action(env: Env) -> None:
    pkcheck = _script(env.base / "pkcheck", "exit 0")
    provider = PolkitProvider(pkcheck=pkcheck, pkaction=_pkaction(env.base, "auth_self_keep"))
    assert "auth_self" in (provider.unavailable_reason(_request()) or "")


def test_pkcheck_gets_the_daemon_pid_and_interaction_flag(env: Env) -> None:
    log = env.base / "args"
    pkcheck = _script(env.base / "pkcheck", f'printf "%s\\n" "$@" > {log}; exit 0')
    provider = PolkitProvider(pkcheck=pkcheck, pkaction=_pkaction(env.base))
    provider.check(_request(), "the reason", 5)
    args = log.read_text().splitlines()
    assert args[:2] == ["--action-id", Action.RUN_RESUME.polkit_id]
    assert args[2:4] == ["--process", str(os.getpid())]
    assert "--allow-user-interaction" in args
    assert "the reason" in args


# -- Linux: sudo fallback refusals (X8) ---------------------------------------------------


def test_sudo_fallback_refuses_passwordless_sudo(env: Env) -> None:
    sudo = _script(env.base / "sudo", "exit 0")
    provider = SudoProvider(sudo=sudo)
    assert provider.passwordless()
    assert provider.check(_request(), "reason", 5) is Result.FAILED


def test_sudo_fallback_needs_a_controlling_terminal(env: Env) -> None:
    sudo = _script(env.base / "sudo", "exit 1")
    child = subprocess.Popen(
        ["/bin/sleep", "5"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        assert controlling_tty(child.pid) is None
        request = PresenceRequest(
            action=Action.RUN_RESUME, target="r", params={}, peer_pid=child.pid
        )
        provider = SudoProvider(sudo=sudo)
        assert provider.unavailable_reason(request) is not None
        assert provider.check(request, "reason", 5) is Result.UNAVAILABLE
    finally:
        child.kill()
        child.wait()


# -- macOS: the Swift helper, compiled for real -------------------------------------------


@pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("swiftc") is None, reason="needs macOS and swiftc"
)
def test_macos_helper_builds_and_never_prompts_without_a_reason(env: Env) -> None:
    from krewkal.core.presence.macos_auth import (
        MacOSProvider,
        build_helper,
        ensure_helper,
        signature_state,
    )

    helper = build_helper(env.kk_home.root / "bin" / "krewkal-presence")
    assert stat.S_IMODE(helper.stat().st_mode) == 0o700
    assert ensure_helper(helper) == helper
    probe = subprocess.run([str(helper), "--probe"], capture_output=True, check=False)
    assert probe.stdout.strip() in (b"available", b"unavailable")
    usage = subprocess.run([str(helper), "--bogus"], capture_output=True, check=False)
    assert (usage.returncode, usage.stdout.strip()) == (64, b"usage")
    empty = subprocess.run([str(helper), "--check"], input=b"", capture_output=True, check=False)
    assert (empty.returncode, empty.stdout.strip()) == (64, b"usage")
    assert signature_state(helper).valid
    provider = MacOSProvider(helper=helper, dev_build=True, require_gui=False)
    assert provider.unavailable_reason(None) == "presence helper changed since the daemon started"
    provider.pin()
    assert provider.unavailable_reason(None) is None
    helper.write_bytes(helper.read_bytes() + b"\0")
    assert provider.unavailable_reason(None) == "presence helper changed since the daemon started"


def test_macos_provider_maps_helper_words(env: Env) -> None:
    from krewkal.core.presence.macos_auth import MacOSProvider

    for word, code, result in (
        ("ok", 0, Result.OK),
        ("ok", 1, Result.FAILED),
        ("cancelled", 2, Result.CANCELLED),
        ("weird", 0, Result.FAILED),
    ):
        helper = Path(_script(env.base / "helper", f"cat >/dev/null; echo {word}; exit {code}"))
        provider = MacOSProvider(helper=helper, dev_build=True, require_gui=False)
        assert provider.check(_request(), "reason", 5) is result


def test_release_build_refuses_unsigned_helper(env: Env) -> None:
    from krewkal.core.presence.macos_auth import MacOSProvider

    helper = Path(_script(env.base / "helper", "echo ok"))
    provider = MacOSProvider(helper=helper, dev_build=False, require_gui=False)
    provider.pin()
    assert "signature" in (provider.unavailable_reason(None) or "")
