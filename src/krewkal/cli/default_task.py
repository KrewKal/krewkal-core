"""The default task, now in :mod:`krewkal.core.default_task` (the daemon writes it too
when it opens a run on its own, ADR 0030). Kept here so existing imports work."""

from krewkal.core.default_task import (
    MAX_TASK_LINE,
    TASKS_DIR,
    DefaultTask,
    DefaultTaskError,
    check_task_line,
    default_task_text,
    repo_and_branch,
    write_default_task,
)

__all__ = [
    "MAX_TASK_LINE",
    "TASKS_DIR",
    "DefaultTask",
    "DefaultTaskError",
    "check_task_line",
    "default_task_text",
    "repo_and_branch",
    "write_default_task",
]
