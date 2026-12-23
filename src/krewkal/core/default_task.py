"""The default task for ``krewkal run start`` without a task file (task-file.md section 7).

Every run is bound to one task file. When the person gives none, the CLI writes a short
``code_task`` file under ``<workspace>/.krewkal/tasks/`` and starts the run on it, so the
daemon reads, hashes and checks it exactly like a task file the person wrote. The file:

- is named after the SHA-256 of its own content, so a later start never rewrites a file
  a live run is bound to, and the same inputs give the same file (and the same task id);
- has no front matter, so scope, egress, caps, deadline and freeze all come from the
  policy defaults (task-file.md section 2), and the policy's rule modes apply unchanged;
- takes its title from the repository (or folder) name and the git branch, or from the
  one-line ``--task`` text.

The daemon writes the same kind of file, named ``auto-<hash>``, when it opens an automatic
run (ADR 0030).

Agents cannot change the file during a run: writes to any ``.krewkal/`` folder are denied
by ``builtin.self_protection``.
"""

from __future__ import annotations

import hashlib
import subprocess
from dataclasses import dataclass
from pathlib import Path

from krewkal.core.paths import WORKSPACE_DIR_NAME, atomic_write

TASKS_DIR = "tasks"
MAX_TASK_LINE = 300
MAX_NAME = 80
GIT_TIMEOUT_S = 5.0


class DefaultTaskError(Exception):
    """The default task cannot be written. ``code`` is a local API error name."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class DefaultTask:
    """A default task file: where it is, what it says, and whether this call wrote it."""

    rel_path: str
    title: str
    content: str
    written: bool


def _printable(text: str, limit: int) -> str:
    """One line of printable characters (no control, format or bidi characters)."""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in text)
    return " ".join(cleaned.split())[:limit]


def check_task_line(text: str) -> str:
    """The ``--task`` text, trimmed. Raises :class:`DefaultTaskError` (``invalid_params``)."""
    if any(not ch.isprintable() and ch not in " \t" for ch in text):
        raise DefaultTaskError(
            "invalid_params",
            "--task must be one line of plain text, without control or invisible characters",
        )
    line = " ".join(text.split())
    if not line:
        raise DefaultTaskError("invalid_params", "--task is empty")
    if len(line) > MAX_TASK_LINE:
        raise DefaultTaskError(
            "invalid_params",
            f"--task is longer than {MAX_TASK_LINE} characters; write a task file instead "
            "(docs/contracts/task-file.md)",
        )
    return line


def _git(workspace: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(workspace), *args],  # noqa: S607 - git from PATH
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    out = done.stdout.strip()
    return out if done.returncode == 0 and out else None


def repo_and_branch(workspace: Path) -> tuple[str, str | None]:
    """The repository name (the git top-level folder, else the workspace folder) and the
    current branch (``None`` outside git or on a detached HEAD)."""
    top = _git(workspace, "rev-parse", "--show-toplevel")
    name = Path(top).name if top else workspace.name
    branch = _git(workspace, "symbolic-ref", "--short", "-q", "HEAD")
    return (
        _printable(name, MAX_NAME) or "workspace",
        _printable(branch, MAX_NAME) if branch else None,
    )


AUTO_NOTE = (
    "<!-- Written by the KrewKal daemon because agents started work in this workspace and"
    " auto_run is on (ADR 0030). KrewKal does not edit it again. To give the agents a task,"
    ' start a run yourself: krewkal run start --task "<one line>". -->\n'
)
CLI_NOTE = (
    "<!-- Written by 'krewkal run start' because no task file was given. KrewKal does not"
    " edit it again. To change the task, write your own task file"
    " (docs/contracts/task-file.md) and pass it to 'krewkal run start <file>'. -->\n"
)


def default_task_text(
    repo: str, branch: str | None, line: str | None, *, auto: bool = False
) -> tuple[str, str]:
    """The title and the file content of the default task. ``auto`` marks the file the
    daemon writes for an automatic run (ADR 0030), so it never shares a name with one
    written by ``krewkal run start``."""
    where = f"{repo} on branch {branch}" if branch else repo
    title = line or (f"{repo} on {branch}" if branch else repo)
    goal = (
        f"Goal: {line}"
        if line
        else f"Goal: work in {where}. No task was described, so this is the default task."
    )
    criterion = line or "The person who started the run reviews the changes."
    content = (
        (AUTO_NOTE if auto else CLI_NOTE) + f"# Task: {title}\n\n"
        "## Description\n"
        f"{goal}\n"
        f"Workspace: {where}.\n\n"
        "## Technical Requirements\n"
        "- Change files only inside this workspace.\n"
        "- Coordinate through the run's board: post what you are doing and read your inbox.\n\n"
        "## Acceptance Criteria\n"
        f"- {criterion}\n"
    )
    return title, content


def write_default_task(
    workspace: Path, line: str | None = None, *, auto: bool = False
) -> DefaultTask:
    """Write (or reuse) the default task file in ``workspace``.

    Raises :class:`DefaultTaskError` when a file with the expected name exists with other
    content (someone edited it): the person then passes it, or another file, explicitly.
    ``auto`` writes the daemon's file for an automatic run (``auto-<hash>``).
    """
    repo, branch = repo_and_branch(workspace)
    title, content = default_task_text(repo, branch, line, auto=auto)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
    prefix = "auto" if auto else "default"
    rel = f"{WORKSPACE_DIR_NAME}/{TASKS_DIR}/{prefix}-{digest}.code-task.md"
    path = workspace / rel
    if path.is_symlink():
        raise DefaultTaskError("task_invalid", f"{rel} is a symbolic link; remove it")
    if path.exists():
        try:
            same = path.read_bytes() == content.encode("utf-8")
        except OSError as exc:
            raise DefaultTaskError(
                "task_invalid", f"cannot read {rel}: {type(exc).__name__}"
            ) from exc
        if not same:
            raise DefaultTaskError(
                "task_invalid",
                f"{rel} was edited after KrewKal wrote it; start the run with "
                f"'krewkal run start {rel}' or delete it",
            )
        return DefaultTask(rel, title, content, written=False)
    for folder in (workspace / WORKSPACE_DIR_NAME, path.parent):
        if not folder.exists():
            folder.mkdir(mode=0o700)
        if folder.is_symlink() or not folder.is_dir():
            raise DefaultTaskError(
                "task_invalid", f"{folder.relative_to(workspace)} is not a plain folder"
            )
    atomic_write(path, content, mode=0o644)
    return DefaultTask(rel, title, content, written=True)
