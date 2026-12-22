# 23. A default task for `run start`, and a Box launcher pinned to one package folder

Date: 2026-12-23

## Status

Accepted. Changes [task-file.md](../contracts/task-file.md), [cli.md](../contracts/cli.md), [run.md](../contracts/run.md), [box.md](../contracts/box.md) and [STATUS.md](../STATUS.md).

## Context

**Default task.** Every run is bound to one task file (run.md). A new user had to write a `code_task` or SOP file with three required sections before the first `krewkal run start`, which is the step most people stop at. Most first runs do not need narrower limits than the policy's defaults; they need a run so the board, the recorder and the guardrails are on.

**Box launcher.** `tests/integrations/test_box_profile.py::test_launcher_fails_closed_when_krewkal_cannot_be_imported` failed on a developer Mac (exit 0, no output) and passed in CI. The launcher put the pinned package folder first on `sys.path` and imported the shim; the test pinned an empty folder and expected exit 2. Under `python -I` the test interpreter still loads the virtual environment's `site-packages`, and there the editable install's `.pth` file puts this checkout's `src` on the path, so `krewkal` imported from there and the real shim ran (no run for that folder, so it allowed the call). So the launcher did fail closed when no `krewkal` existed anywhere, but it silently used any other `krewkal` it could find, of any version, when the pinned folder was missing or unreadable. Reading it again also showed a second gap: an exception raised inside the shim's `main()` ended the launcher with a traceback and exit 1, which Claude Code reads as a non-blocking error and then runs the tool.

## Decision

1. **`krewkal run start` without a task file writes a default task and starts the run on it.** The CLI checks that the workspace has an applied policy (`policy.status`), then writes `.krewkal/tasks/default-<12 hex>.code-task.md` and calls `run.start` with that path. The daemon reads, hashes and checks it like any task file; the local API does not change. The file:
   - has no front matter, so scope, scratch, egress, caps, deadline and freeze are the policy defaults and every rule keeps the mode the policy sets;
   - is titled `<repo> on <branch>` (the git top-level folder name, else the workspace folder name; the branch from `git symbolic-ref`, left out outside git or on a detached HEAD), with control and invisible characters replaced;
   - is named after the SHA-256 of its content, so a later start never rewrites a file a live run is bound to, and the same inputs give the same task id. An existing file with that name and other content (someone edited it) is not overwritten: the start fails with `task_invalid` and names the file.
2. **`--task "<one line>"`** gives the default task its title, goal and single acceptance criterion. It must be one line of printable text, at most 300 characters; otherwise the CLI exits 2 with `invalid_params`. A task file and `--task` together are a usage error.
3. **The CLI says it used a default** on stderr (also with `--json`; not with `--quiet`): the file, the title, that the limits come from the policy defaults, the rule mode counts, and, without `--task`, that the off-task drift rule has little task text to compare posts with.
4. **Presence is unchanged.** The run start prompt shows the resolved title, scope, egress, caps and deadline as before.
5. **The Box launcher imports KrewKal only from the pinned folder.** After the import it checks that `krewkal.__file__` lies under the pinned package folder; a `krewkal` found anywhere else counts as not importable. On the policy path it exits 2 when the import fails and when `main()` raises; on other paths an import failure stays silent (exit 0) and a crash keeps its traceback. The check uses `os.path.abspath`, not `realpath`, so it needs no extra file-system access inside the box.
6. **The tests isolate.** The import test pins an empty folder and passes whether or not the test interpreter can import another `krewkal`; new tests cover a broken pinned package, a working decoy `krewkal` later on `sys.path` whose shim would allow everything, and a shim that raises.

## Not changed

- The task file format and the tighten-only merge (task-file.md section 2). The default task has no front matter, so it cannot widen anything.
- The local API: `run.start` still takes `{workspace, task_path}`.
- Agents still cannot edit the default task during a run: writes to any `.krewkal/` folder hit `builtin.self_protection`.

## Consequences

- `krewkal init` followed by `krewkal run start` is enough for a first run.
- The default task's text is short, so the lexical off-task score has little to match: in a policy that enforces `off_task` with action `pause`, a run on the bare default task can pause on ordinary posts. The CLI says so and suggests `--task` or a task file. The starter policy keeps every rule in shadow.
- Default task files collect under `.krewkal/tasks/`, one per distinct title and `--task` text. They are small; deleting one that no live run uses is safe.
- A file is written before the presence prompt. If the person declines, the file stays; the next start reuses it.
- A Box run whose pinned package folder is missing or unreadable now blocks every tool call on the policy path instead of running another installed copy of KrewKal.
