"""Box profile generation (box.md section 2, ADR 0018)."""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from krewkal.core.paths import SHORT_TMP_ROOT, socket_dir_for
from krewkal.integrations.box.profile import (
    LAUNCHER,
    POLICY_FILE,
    PROFILE_FILE,
    SETTINGS_FILE,
    ProfileError,
    ShimLaunch,
    box_path,
    generate_profile,
    profile_name,
    write_profile,
)
from tests.integrations.box_helpers import FIXTURES, inputs

PROFILE_DIR = "/home/dev/.krewkal-box/profiles/kk-claude-"
UPDATE = os.environ.get("KREWKAL_UPDATE_FIXTURES") == "1"


def _toml(files: dict[str, bytes]) -> dict[str, object]:
    path = next(p for p in files if p.endswith(PROFILE_FILE))
    return tomllib.loads(files[path].decode("ascii"))


def _file(files: dict[str, bytes], name: str) -> str:
    return next(d for p, d in files.items() if p.endswith("/" + name)).decode("ascii")


def test_generation_is_deterministic_and_matches_the_fixture() -> None:
    first = generate_profile(inputs())
    second = generate_profile(inputs())
    assert first.files == second.files
    assert first.sha256 == second.sha256
    for name in (PROFILE_FILE, POLICY_FILE, LAUNCHER, SETTINGS_FILE):
        suffix = ".txt" if name.endswith(".py") else ""
        fixture = FIXTURES / f"generated-{name}{suffix}"
        text = _file(dict(first.files), name)
        if UPDATE:
            fixture.write_text(text)
        assert text == fixture.read_text(), name


def test_profile_name_is_short_and_stable() -> None:
    name = profile_name("run_01JF8Z0A1B2C3D4E5F6G7H8J9K", "claude_code")
    assert name == profile_name("run_01JF8Z0A1B2C3D4E5F6G7H8J9K", "claude_code")
    assert name.startswith("kk-claude-")
    assert len(name) == len("kk-claude-") + 8


def test_no_write_grant_on_krewkal_home_or_settings_for_the_agent() -> None:
    profile = _toml(dict(generate_profile(inputs()).files))
    agent = profile["agent"]
    assert isinstance(agent, dict)
    fs = agent["filesystem"]
    assert "write" not in fs
    assert "write_file" not in fs
    assert fs["deny"][:2] == ["~/.krewkal", "~/proj/.krewkal"]
    assert "~/.ssh" in fs["deny"]


def test_dogwood_rules_cover_home_settings_scope_and_path_rules() -> None:
    text = _file(dict(generate_profile(inputs()).files), POLICY_FILE)
    assert '@id("krewkal_home")' in text
    assert '"~/.krewkal/*"' in text
    assert '@id("krewkal_tool_settings")' in text
    for folder in ("~/proj/.claude/*", "~/proj/.kiro/*", "~/.claude/*", "~/.codex/*"):
        assert f'"{folder}"' in text
    assert '@id("krewkal_scope")' in text
    assert '!(context.input.path like "~/proj/src/*")' in text
    assert '@id("krewkal_no_env")' in text
    assert '"~/proj/secrets/*"' in text
    assert '@description("Secrets stay put.")' in text
    assert '@id("krewkal_no_ssh")' in text
    assert 'context.input.program_path == "/opt/py/bin/python3.12"' in text


def test_wide_scope_adds_no_scope_rule() -> None:
    text = _file(dict(generate_profile(inputs(scope_write=("**",))).files), POLICY_FILE)
    assert "krewkal_scope" not in text


def test_egress_routes_skip_wildcards_and_bedrock_uses_the_named_profile() -> None:
    generated = generate_profile(inputs())
    profile = _toml(dict(generated.files))
    egress = profile["egress"]
    assert isinstance(egress, dict)
    assert egress["krewkal-0"] == {"destinations": ["example.com"]}
    assert egress["krewkal-1"] == {"destinations": ["pypi.org:443"]}
    assert egress["bedrock"] == {"secret": {"ref": "aws://dev"}}
    assert any("*.github.com" in n for n in generated.notes)
    assert profile["packs"] == ["box/claude", "box/bedrock"]


def test_krewkal_options_win_over_the_persons_options() -> None:
    generated = generate_profile(
        inputs(options=(("claude.import-hooks", "true"), ("claude.host", "anthropic")))
    )
    options = _toml(dict(generated.files))["options"]
    assert isinstance(options, dict)
    assert options["claude"]["import-hooks"] == "false"
    assert options["claude"]["import-mcp"] == "false"
    assert options["claude"]["host"] == "anthropic"


def test_shim_tool_reaches_the_decision_socket_only() -> None:
    profile = _toml(dict(generate_profile(inputs()).files))
    tool = profile["tool"]
    assert isinstance(tool, dict)
    hook = tool["krewkal-hook"]
    assert hook["command"][:2] == ["/opt/py/bin/python3.12", "-I"]
    assert hook["command"][2].startswith("/home/dev/.krewkal/box/profiles/kk-claude-")
    assert hook["filesystem"]["write"] == ["/home/dev/.krewkal/run"]
    assert hook["filesystem"]["deny"] == ["/home/dev/.krewkal/run/krewkald-admin.sock"]


def test_long_home_short_socket_dir_is_granted_to_the_hook_and_denied_to_the_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    deep = "/home/dev/" + "h" * 110
    kh = deep + "/.krewkal"
    short = socket_dir_for(kh)
    assert short.startswith(f"{SHORT_TMP_ROOT}/krewkal-{os.getuid()}/")
    profile = _toml(
        dict(
            generate_profile(
                inputs(
                    user_home=deep,
                    krewkal_home=kh,
                    workspace_root=deep + "/proj",
                    box_home=deep + "/.krewkal-box",
                )
            ).files
        )
    )
    tool = profile["tool"]
    agent = profile["agent"]
    assert isinstance(tool, dict)
    assert isinstance(agent, dict)
    hook = tool["krewkal-hook"]
    assert hook["filesystem"]["write"] == [short]
    assert hook["filesystem"]["deny"] == [short + "/krewkald-admin.sock"]
    assert short in agent["filesystem"]["deny"]


def test_claude_hooks_pass_the_payload_by_argv_through_the_box_shell() -> None:
    generated = generate_profile(inputs())
    args = _toml(dict(generated.files))["agent-args"]
    assert isinstance(args, list)
    assert args[0] == "--settings"
    settings = json.loads(args[1])
    pre = settings["hooks"]["PreToolUse"][0]["hooks"][0]
    assert pre["command"] == "bash"
    assert pre["args"][0] == "-c"
    words = shlex.split(pre["args"][1].replace('"$(cat)"', "PAYLOAD"))
    assert words[:3] == ["/opt/py/bin/python3.12", "-I", words[2]]
    assert words[3:] == [
        "claude_code",
        "PreToolUse",
        "--home",
        "/home/dev/.krewkal",
        "--path",
        "policy",
        "--payload",
        "PAYLOAD",
    ]
    assert json.loads(_file(dict(generated.files), SETTINGS_FILE)) == settings


def test_other_tools_get_no_hooks_and_a_note() -> None:
    generated = generate_profile(inputs(tool="codex", provider_pack=None, aws_profile=None))
    profile = _toml(dict(generated.files))
    assert profile["packs"] == ["box/codex"]
    assert "agent-args" not in profile
    assert any("not wired" in n for n in generated.notes)


@pytest.mark.parametrize(
    "overrides",
    [
        {"tool": "cursor"},
        {"workspace_root": "relative/path"},
        {"workspace_root": '/home/dev/pro"j'},
        {"box_home": "/home/dev/.krewkal/box"},
        {"workspace_root": "/home/dev/.krewkal/ws"},
        {"krewkal_home": "/home/dev/proj/.kk"},
        {"aws_profile": "bad profile"},
        {"provider_pack": "@box/../x"},
        {"options": (("claude.host", "a b"),)},
        {"options": (("Bad Key", "x"),)},
        {"shim": ShimLaunch("relative", "/opt", "/opt")},
    ],
)
def test_unsafe_inputs_are_refused(overrides: dict[str, object]) -> None:
    with pytest.raises(ProfileError):
        generate_profile(inputs(**overrides))


def test_box_path_uses_tilde_only_below_home() -> None:
    assert box_path("/home/dev/x", "/home/dev") == "~/x"
    assert box_path("/home/dev", "/home/dev") == "/home/dev"
    assert box_path("/home/devil/x", "/home/dev") == "/home/devil/x"


def test_write_profile_writes_both_folders_privately(tmp_path: Path) -> None:
    generated = generate_profile(
        inputs(
            workspace_root=str(tmp_path / "ws"),
            user_home=str(tmp_path),
            krewkal_home=str(tmp_path / "kh"),
            box_home=str(tmp_path / "kh-box"),
        )
    )
    stale = Path(generated.directory) / "old.dw"
    stale.parent.mkdir(parents=True)
    stale.write_text("x")
    folder = write_profile(generated)
    assert not stale.exists()
    for path in generated.files:
        mode = stat.S_IMODE(Path(path).stat().st_mode)
        assert mode == 0o600, path
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert (Path(generated.support_directory) / LAUNCHER).exists()


def _launch(launcher: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(launcher), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _launcher_for(tmp_path: Path, package_root: Path) -> Path:
    generated = generate_profile(
        inputs(
            krewkal_home=str(tmp_path / "kh"),
            box_home=str(tmp_path / "kb"),
            user_home=str(tmp_path),
            workspace_root=str(tmp_path / "ws"),
            shim=ShimLaunch("/opt/py/bin/python3.12", "/opt/py", str(package_root)),
        )
    )
    write_profile(generated)
    return Path(generated.support_directory) / LAUNCHER


def _assert_fails_closed(launcher: Path) -> None:
    denied = _launch(launcher, "claude_code", "PreToolUse", "--path", "policy")
    assert denied.returncode == 2, (denied.returncode, denied.stdout, denied.stderr)
    assert "blocked" in denied.stderr
    assert denied.stdout == ""
    quiet = _launch(launcher, "claude_code", "SessionStart", "--path", "context")
    assert (quiet.returncode, quiet.stdout) == (0, "")


def _fake_package(root: Path, init: str, shim_main: str = "") -> Path:
    package = root / "krewkal"
    (package / "connectors" / "shim").mkdir(parents=True)
    (package / "__init__.py").write_text(init)
    (package / "connectors" / "__init__.py").write_text("")
    (package / "connectors" / "shim" / "__init__.py").write_text("")
    (package / "connectors" / "shim" / "main.py").write_text(shim_main)
    return root


def test_launcher_fails_closed_when_krewkal_cannot_be_imported(tmp_path: Path) -> None:
    """The pinned package folder holds no ``krewkal``. The test interpreter can import
    another copy (this checkout, through the virtual environment, also under ``-I``); the
    launcher must not fall back to it."""
    nothing = tmp_path / "nothing"
    nothing.mkdir()
    _assert_fails_closed(_launcher_for(tmp_path, nothing))


def test_launcher_ignores_a_krewkal_outside_the_pinned_folder(tmp_path: Path) -> None:
    """A working ``krewkal`` elsewhere on ``sys.path`` (where an editable install or another
    ``site-packages`` puts it) is not used when the pinned folder has none. The decoy's
    shim would allow every call."""
    decoy = _fake_package(tmp_path / "decoy", "", "def main():\n    return 0\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    launcher = _launcher_for(tmp_path, empty)
    source = launcher.read_text()
    # The decoy goes on sys.path after the pinned folder, as a site-packages entry would.
    extra = f"import sys\nsys.path.append({str(decoy)!r})\n"
    launcher.write_text(source.replace("import os\n", "import os\n" + extra, 1))
    _assert_fails_closed(launcher)


def test_launcher_fails_closed_when_the_pinned_package_is_broken(tmp_path: Path) -> None:
    broken = _fake_package(tmp_path / "broken", 'raise ImportError("broken install")\n')
    _assert_fails_closed(_launcher_for(tmp_path, broken))


def test_launcher_fails_closed_when_the_shim_crashes(tmp_path: Path) -> None:
    crashing = _fake_package(
        tmp_path / "crashing",
        "",
        "def main():\n    raise RuntimeError('shim bug')\n",
    )
    launcher = _launcher_for(tmp_path, crashing)
    denied = _launch(launcher, "claude_code", "PreToolUse", "--path", "policy")
    assert denied.returncode == 2, (denied.returncode, denied.stdout, denied.stderr)
    assert "blocked" in denied.stderr
    observed = _launch(launcher, "claude_code", "PostToolUse", "--path", "observe")
    assert observed.returncode == 1
    assert "shim bug" in observed.stderr


def test_launcher_runs_the_shim_with_an_argv_payload(tmp_path: Path) -> None:
    import krewkal

    package_root = str(Path(krewkal.__file__).resolve().parent.parent)
    generated = generate_profile(
        inputs(
            krewkal_home=str(tmp_path / "kh"),
            box_home=str(tmp_path / "kb"),
            user_home=str(tmp_path),
            workspace_root=str(tmp_path / "ws"),
            shim=ShimLaunch(sys.executable, sys.base_prefix, package_root),
        )
    )
    write_profile(generated)
    launcher = Path(generated.support_directory) / LAUNCHER
    payload = json.dumps(
        {"session_id": "s", "cwd": str(tmp_path), "tool_name": "Bash", "tool_input": {}}
    )
    done = _launch(
        launcher,
        "claude_code",
        "PreToolUse",
        "--home",
        str(tmp_path / "kh"),
        "--path",
        "policy",
        "--payload",
        payload,
    )
    assert done.returncode == 2  # no daemon: the policy path fails closed
    assert "KrewKal could not check this call" in done.stderr
