"""``krewkal run start`` without a task file (task-file.md section 7, ADR 0023)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from krewkal.board.run_limits import resolve_limits
from krewkal.core import default_task
from krewkal.core.task_loader import DefaultTaskLoader
from krewkal.policy.policy_file import STARTER_POLICY, parse_policy
from tests.presence.presence_helpers import Env, make_daemon, run_cli, serving

HAS_GIT = shutil.which("git") is not None


def _tasks(env: Env) -> list[Path]:
    folder = env.workspace / ".krewkal" / "tasks"
    return sorted(folder.iterdir()) if folder.is_dir() else []


def test_start_without_a_task_file_uses_a_default_task(env: Env) -> None:
    with serving(make_daemon(env), env.workspace):
        start = run_cli(env, ["--json", "run", "start"])
        assert start.returncode == 0, start.stderr
        run = json.loads(start.stdout)
        assert "default task (written now)" in start.stderr
        assert "policy defaults" in start.stderr
        assert "--task" in start.stderr  # the off-task tip
        (path,) = _tasks(env)
        assert run["task"]["path"] == f".krewkal/tasks/{path.name}"
        assert run["task"]["title"] == env.workspace.name
        assert run["task"]["format"] == "code_task"
        assert run["state"] == "active"
        # The same workspace again: the file is reused, the live run refuses a second one.
        before = path.read_bytes()
        again = run_cli(env, ["run", "start"])
        assert again.returncode == 5
        assert "written now" not in again.stderr
        assert path.read_bytes() == before
        assert _tasks(env) == [path]


def test_start_with_one_line_task(env: Env) -> None:
    with serving(make_daemon(env), env.workspace):
        start = run_cli(env, ["--json", "run", "start", "--task", "Add an email validator"])
        assert start.returncode == 0, start.stderr
        run = json.loads(start.stdout)
        assert run["task"]["title"] == "Add an email validator"
        assert "Tip:" not in start.stderr
        (path,) = _tasks(env)
        text = path.read_text(encoding="utf-8")
        assert "Goal: Add an email validator" in text
        assert "## Acceptance Criteria\n- Add an email validator\n" in text


def test_default_task_limits_come_from_the_policy(env: Env) -> None:
    task = default_task.write_default_task(env.workspace, "Fix the parser")
    loaded = DefaultTaskLoader().load(str(env.workspace), task.rel_path)
    assert loaded.front_matter is None
    assert loaded.title == "Fix the parser"
    assert loaded.acceptance_criteria == ("Fix the parser",)
    policy = parse_policy(STARTER_POLICY.encode("ascii")).doc
    limits = resolve_limits(policy, loaded.front_matter)
    assert limits.scope_write == tuple(policy["defaults"]["scope"]["write"])
    assert limits.deadline == policy["defaults"]["deadline"]
    assert not limits.widenings


def test_no_policy_means_no_file(env: Env) -> None:
    with serving(make_daemon(env)):
        start = run_cli(env, ["--json", "run", "start"])
        assert start.returncode == 5
        assert json.loads(start.stdout)["error"]["code"] == "policy_unapproved"
        assert _tasks(env) == []


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["run", "start", "tasks/x.code-task.md", "--task", "both"], "invalid_params"),
        (["run", "start", "--task", "line one\nline two"], "invalid_params"),
        (["run", "start", "--task", "hidden \u202e text"], "invalid_params"),
        (["run", "start", "--task", "   "], "invalid_params"),
        (["run", "start", "--task", "x" * 301], "invalid_params"),
    ],
)
def test_bad_task_arguments_are_usage_errors(env: Env, args: list[str], code: str) -> None:
    with serving(make_daemon(env), env.workspace):
        proc = run_cli(env, ["--json", *args])
        assert proc.returncode == 2
        assert json.loads(proc.stdout)["error"]["code"] == code
        assert _tasks(env) == []


def test_an_edited_default_task_is_not_overwritten(env: Env) -> None:
    task = default_task.write_default_task(env.workspace)
    path = env.workspace / task.rel_path
    path.write_text(task.content + "\nMore.\n", encoding="utf-8")
    with serving(make_daemon(env), env.workspace):
        proc = run_cli(env, ["--json", "run", "start"])
        assert proc.returncode == 1
        error = json.loads(proc.stdout)["error"]
        assert error["code"] == "task_invalid"
        assert "was edited" in error["message"]
    assert path.read_text(encoding="utf-8").endswith("More.\n")


@pytest.mark.skipif(not HAS_GIT, reason="git is not installed")
def test_title_names_the_repository_and_branch(tmp_path: Path) -> None:
    repo = tmp_path / "shop-api"
    sub = repo / "service"
    sub.mkdir(parents=True)
    subprocess.run(
        ["git", "init", "-q", "-b", "feature/login", str(repo)],  # noqa: S607
        check=True,
        capture_output=True,
    )
    assert default_task.repo_and_branch(sub) == ("shop-api", "feature/login")
    title, content = default_task.default_task_text("shop-api", "feature/login", None)
    assert title == "shop-api on feature/login"
    assert "Workspace: shop-api on branch feature/login." in content


def test_outside_git_the_folder_name_is_the_title(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    assert default_task.repo_and_branch(folder) == ("plain", None)
    title, _ = default_task.default_task_text("plain", None, None)
    assert title == "plain"


def test_names_are_cleaned() -> None:
    assert default_task._printable("re\u202epo\x00x", 80) == "re po x"
    assert default_task._printable("a" * 100, 80) == "a" * 80
