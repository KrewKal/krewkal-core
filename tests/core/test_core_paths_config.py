"""The home layout and its permission checks, kill-file detection, the user config and
the task-file loader."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from krewkal.core.config import load_config, parse_config, write_config
from krewkal.core.errors import ApiError, ConfigError, UnsafeHomeError
from krewkal.core.paths import (
    KrewkalHome,
    check_private,
    kill_file_present,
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


def test_long_socket_path_is_refused(tmp_path: Path) -> None:
    deep = KrewkalHome.resolve(tmp_path / ("x" * 90))
    with pytest.raises(UnsafeHomeError, match="too long"):
        deep.ensure()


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
