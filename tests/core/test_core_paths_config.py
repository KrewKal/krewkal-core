"""The home layout and its permission checks, kill-file detection, the user config and
the task-file loader."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from krewkal.core import paths
from krewkal.core.config import load_config, parse_config, write_config
from krewkal.core.errors import ApiError, ConfigError, UnsafeHomeError
from krewkal.core.paths import (
    MAX_SOCKET_PATH,
    KrewkalHome,
    check_private,
    kill_file_present,
    socket_dir_for,
    workspace_kill_file,
)
from krewkal.core.schemas import contracts_dir
from krewkal.core.task_loader import DefaultTaskLoader
from tests.core.core_helpers import CODE_TASK, write_task

EXAMPLES = contracts_dir() / "examples"

# -- paths -----------------------------------------------------------------------------


def test_home_resolution_prefers_explicit_over_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KREWKAL_HOME", str(tmp_path / "env"))
    assert KrewkalHome.resolve().root == tmp_path / "env"
    assert KrewkalHome.resolve(tmp_path / "flag").root == tmp_path / "flag"
    monkeypatch.delenv("KREWKAL_HOME")
    assert KrewkalHome.resolve().root == Path.home() / ".krewkal"


def test_ensure_creates_private_layout(home: KrewkalHome) -> None:
    for path in home.private_dirs():
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert home.decision_socket.name == "krewkald.sock"
    assert home.admin_socket.name == "krewkald-admin.sock"
    assert home.decision_socket.parent == home.admin_socket.parent == home.run_dir


@pytest.mark.parametrize("mode", [0o755, 0o750, 0o770, 0o701])
def test_loose_run_dir_is_refused(home: KrewkalHome, mode: int) -> None:
    os.chmod(home.run_dir, mode)
    with pytest.raises(UnsafeHomeError):
        home.ensure()


def test_foreign_owner_is_refused(home: KrewkalHome) -> None:
    with pytest.raises(UnsafeHomeError, match="owned by uid"):
        check_private(home.run_dir, uid=os.getuid() + 1)


def test_symlinked_dir_is_refused(home: KrewkalHome, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o700)
    link = home.root / "linked"
    link.symlink_to(target)
    with pytest.raises(UnsafeHomeError, match="symbolic link"):
        check_private(link)


@pytest.fixture
def short_root(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A private stand-in for ``/tmp`` as the parent of short socket directories."""
    root = Path(tempfile.mkdtemp(prefix="kks", dir="/tmp"))
    monkeypatch.setattr(paths, "SHORT_TMP_ROOT", str(root))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _long_home(short_root: Path, length: int = 120) -> KrewkalHome:
    """A home whose own path is ``length`` characters, like a deep container HOME."""
    prefix = str(short_root / "u") + "/"
    return KrewkalHome(Path(prefix + "h" * (length - len(prefix))))


def test_short_home_keeps_sockets_in_run(home: KrewkalHome) -> None:
    assert not home.short_sockets
    assert home.socket_dir == home.run_dir
    assert socket_dir_for(str(home.root)) == str(home.run_dir)


def test_long_home_moves_sockets_to_a_short_private_dir(short_root: Path) -> None:
    deep = _long_home(short_root)
    assert len(str(deep.root)) == 120
    deep.ensure()
    assert deep.short_sockets
    assert deep.socket_dir.parent == short_root / f"krewkal-{os.getuid()}"
    for sock in (deep.decision_socket, deep.admin_socket):
        assert len(os.fsencode(sock)) <= MAX_SOCKET_PATH
    for path in (deep.socket_dir.parent, deep.socket_dir):
        info = path.lstat()
        assert stat.S_ISDIR(info.st_mode)
        assert stat.S_IMODE(info.st_mode) == 0o700
        assert info.st_uid == os.getuid()
    # The pid file stays in the home; only the sockets move.
    assert deep.pid_file.parent == deep.root / "run"
    # Two homes never share a socket directory.
    other = KrewkalHome(Path(str(deep.root) + "x"))
    assert other.socket_dir != deep.socket_dir
    assert other.socket_dir.parent == deep.socket_dir.parent


def test_short_socket_dir_owned_by_someone_else_is_refused(
    short_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deep = _long_home(short_root)
    base = deep.socket_dir.parent
    # A link planted where the shared parent goes is refused, not followed.
    elsewhere = short_root / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    base.symlink_to(elsewhere)
    with pytest.raises(UnsafeHomeError, match="symbolic link"):
        deep.ensure()
    base.unlink()
    # A parent that another user made first is refused. Without root the test cannot
    # chown, so the ownership check for the short directories runs as uid + 1.
    real_check = paths.check_private
    short = (str(base), str(deep.socket_dir))

    def as_other_user(path: Path, uid: int | None = None) -> None:
        other = os.getuid() + 1 if str(path) in short else uid
        real_check(path, other)

    monkeypatch.setattr(paths, "check_private", as_other_user)
    with pytest.raises(UnsafeHomeError, match="owned by uid"):
        deep.ensure()


def test_planted_link_is_refused_and_its_target_left_alone(short_root: Path) -> None:
    deep = _long_home(short_root)
    base = deep.socket_dir.parent
    # A dangling link: creating the directory must not follow it.
    base.symlink_to(short_root / "missing")
    with pytest.raises(UnsafeHomeError):
        deep.ensure()
    assert not (short_root / "missing").exists()
    base.unlink()
    # A link to a loose directory: refused, and the target's mode is not changed.
    target = short_root / "target"
    target.mkdir()
    os.chmod(target, 0o755)  # noqa: S103 - the loose target the link points at
    base.symlink_to(target)
    with pytest.raises(UnsafeHomeError, match="symbolic link"):
        deep.ensure()
    assert stat.S_IMODE(target.stat().st_mode) == 0o755


def test_loose_short_socket_dir_is_refused(short_root: Path) -> None:
    deep = _long_home(short_root)
    base = deep.socket_dir.parent
    loose = 0o750  # group can read and enter: still refused
    base.mkdir(mode=loose)
    os.chmod(base, loose)
    with pytest.raises(UnsafeHomeError, match=r"must be mode 0700"):
        deep.ensure()


def test_xdg_runtime_dir_is_preferred_when_private(
    short_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = short_root / "rt"
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    deep = _long_home(short_root)
    assert deep.socket_dir.parent == runtime / "krewkal"
    deep.ensure()
    assert stat.S_IMODE((runtime / "krewkal").stat().st_mode) == 0o700
    # A runtime dir that others can read is not trusted: fall back to the /tmp form.
    loose = 0o750
    os.chmod(runtime, loose)
    assert deep.socket_dir.parent == short_root / f"krewkal-{os.getuid()}"
    monkeypatch.setenv("XDG_RUNTIME_DIR", "relative/dir")
    assert deep.socket_dir.parent == short_root / f"krewkal-{os.getuid()}"


def test_shim_uses_the_same_socket_path(short_root: Path) -> None:
    from krewkal.connectors.shim.main import socket_path

    deep = _long_home(short_root)
    assert socket_path(str(deep.root)) == str(deep.decision_socket)


def test_too_long_even_when_short_is_refused(
    short_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "SHORT_TMP_ROOT", str(short_root / ("y" * 90)))
    deep = _long_home(short_root)
    with pytest.raises(UnsafeHomeError, match="too long"):
        deep.ensure()
    assert not deep.socket_dir.parent.exists()  # refused before anything is created


def test_kill_file_any_type_counts(tmp_path: Path) -> None:
    target = tmp_path / "KILL"
    assert not kill_file_present(target)
    target.mkdir()
    assert kill_file_present(target)
    target.rmdir()
    target.symlink_to(tmp_path / "missing")
    assert kill_file_present(target)
    assert workspace_kill_file(tmp_path) == tmp_path / ".krewkal" / "KILL"


# -- user config -----------------------------------------------------------------------


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("user-config.invalid.*.toml")))
def test_invalid_config_examples_fail(path: Path) -> None:
    with pytest.raises(ConfigError):
        parse_config(path.read_bytes())


def test_valid_config_example_and_hand_edit_detection(home: KrewkalHome) -> None:
    text = (EXAMPLES / "user-config.valid.toml").read_text()
    digest = write_config(home.config, text)
    assert stat.S_IMODE(home.config.stat().st_mode) == 0o600
    loaded = load_config(home.config, digest)
    assert loaded.judges_enabled
    assert not loaded.hand_edited
    assert loaded.linux_presence_fallback == "none"
    with home.config.open("a") as fh:
        fh.write("\n# edited by hand\n")
    edited = load_config(home.config, digest)
    assert edited.hand_edited
    assert not edited.judges_enabled
    assert edited.notes


def test_missing_config_is_empty(home: KrewkalHome) -> None:
    loaded = load_config(home.config, None)
    assert loaded.data == {"schema": "krewkal.config/1"}
    assert loaded.judges_enabled


def test_config_limits(home: KrewkalHome) -> None:
    with pytest.raises(ConfigError, match="larger"):
        parse_config(b"#" * (64 * 1024 + 1))
    with pytest.raises(ConfigError, match="TOML"):
        parse_config(b"schema = ")
    with pytest.raises(ConfigError, match="validation"):
        write_config(home.config, 'schema = "krewkal.config/1"\napi_key = "sk-x"\n')
    home.config.write_text('schema = "krewkal.config/1"\n')
    os.chmod(home.config, 0o644)
    with pytest.raises(ConfigError, match="0600"):
        load_config(home.config, None)


# -- task loader -----------------------------------------------------------------------

LOADER = DefaultTaskLoader()


def test_code_task_with_front_matter(tmp_path: Path) -> None:
    write_task(tmp_path, "krewkal:\n  version: 1\n  caps:\n    max_agents: 4\nother: 1\n")
    task = LOADER.load(str(tmp_path), "task.md")
    assert task.format == "code_task"
    assert task.title == "Create Email Validator Function"
    assert task.front_matter == {"version": 1, "caps": {"max_agents": 4}}
    assert task.sha256.startswith("sha256:")
    assert task.rel_path == "task.md"


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("task-frontmatter.valid.*.md")))
def test_contract_examples_load(path: Path, tmp_path: Path) -> None:
    raw = path.read_bytes()
    # The SOP-shaped example is a front-matter example; an SOP file ends in .sop.md.
    name = path.stem + (".sop.md" if b"## Steps" in raw else ".md")
    (tmp_path / name).write_bytes(raw)
    LOADER.load(str(tmp_path), name)


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("task-frontmatter.invalid.*.md")))
def test_contract_invalid_examples_fail(path: Path, tmp_path: Path) -> None:
    (tmp_path / path.name).write_bytes(path.read_bytes())
    with pytest.raises(ApiError) as exc:
        LOADER.load(str(tmp_path), path.name)
    assert exc.value.code == "task_invalid"


def _problems(tmp_path: Path, name: str, text: str) -> list[str]:
    (tmp_path / name).write_text(text, encoding="utf-8")
    with pytest.raises(ApiError) as exc:
        LOADER.load(str(tmp_path), name)
    assert exc.value.code == "task_invalid"
    return list(exc.value.data["problems"])


def test_sop_missing_steps(tmp_path: Path) -> None:
    problems = _problems(tmp_path, "a.sop.md", "# Deploy\n\n## Overview\nx\n")
    assert problems == ["missing section: Steps"]


def test_unknown_format(tmp_path: Path) -> None:
    assert "unknown task format" in _problems(tmp_path, "t.md", "# Notes\n")[0]


def test_aliases_and_bidi_controls_refused(tmp_path: Path) -> None:
    alias = "---\na: &x 1\nb: *x\n---\n" + CODE_TASK
    assert "YAML" in _problems(tmp_path, "t.md", alias)[0]
    bidi = CODE_TASK.replace("Write", "Wr\u202eite")
    assert "U+202E" in _problems(tmp_path, "t.md", bidi)[0]


def test_task_outside_workspace_refused(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    write_task(tmp_path, name="outside.md")
    (ws / "link.md").symlink_to(tmp_path / "outside.md")
    for path in ("../outside.md", "link.md", str(tmp_path / "outside.md")):
        with pytest.raises(ApiError, match="not valid"):
            LOADER.load(str(ws), path)


def test_oversized_and_non_utf8(tmp_path: Path) -> None:
    assert "256 KiB" in _problems(tmp_path, "t.md", CODE_TASK + "x" * 300_000)[0]
    (tmp_path / "b.md").write_bytes(b"# Task: x\xff\n")
    with pytest.raises(ApiError):
        LOADER.load(str(tmp_path), "b.md")


def test_missing_sections_are_named_in_the_message(tmp_path: Path) -> None:
    # A factory run's task file had only a title and acceptance criteria; the CLI said
    # only "the task file is not valid" (ADR 0021).
    (tmp_path / "t.md").write_text("# Task: M1 core\n\n## Acceptance Criteria\n- ok\n", "utf-8")
    with pytest.raises(ApiError) as exc:
        LOADER.load(str(tmp_path), "t.md")
    assert exc.value.data["problems"] == [
        "missing section: Description",
        "missing section: Technical Requirements",
    ]
    assert "missing section: Description" in exc.value.message
    assert "missing section: Technical Requirements" in exc.value.message
    assert "## Acceptance Criteria" in exc.value.message
    assert str(exc.value) == exc.value.message


def test_task_frontmatter_scratch_validates(tmp_path: Path) -> None:
    text = (
        '---\nkrewkal:\n  version: 1\n  scope:\n    scratch: ["build/review/**"]\n---\n'
        "# Task: T\n\n## Description\nd\n\n## Technical Requirements\nr\n\n"
        "## Acceptance Criteria\n- a\n"
    )
    (tmp_path / "t.md").write_text(text, "utf-8")
    task = LOADER.load(str(tmp_path), "t.md")
    assert task.front_matter is not None
    assert task.front_matter["scope"] == {"scratch": ["build/review/**"]}
