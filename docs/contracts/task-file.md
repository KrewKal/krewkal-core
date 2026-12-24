# Task file

Contract: task file format `code_task` and `sop`, front matter `krewkal` version 1. Schema: [`task-frontmatter.schema.json`](task-frontmatter.schema.json). Owner: policy. Status: built in `krewkal.core.task_loader` (format, required sections, front matter, size and control-character checks, task text, acceptance criteria and reference paths in `krewkal.policy.acceptance`); used by `run start`. The task text, criteria and reference paths are stored with the run's start context.

Every run is bound to one task file. Without one, `krewkal run start` writes a default task file (section 7). The task file says what the agents are meant to do, and the optional front matter says what they may touch. KrewKal reads two formats from the Strands agent-sop project (Apache-2.0) and adds one front-matter block for the fields agent-sop does not have.

## 1. Accepted formats

### 1.1 agent-sop code task (`format: code_task`)

The layout defined by agent-sop's `code-task-generator.sop.md` ("Code Task Format Specification"). KrewKal reads it like this:

| Section | Required by KrewKal | Used for |
|---|---|---|
| `# Task: <name>` (first level-1 heading) | yes | `task.title` |
| `## Description` | yes | task text for the off-task drift score |
| `## Technical Requirements` | yes | task text |
| `## Acceptance Criteria` | yes | task text; each list item is a criterion for the advisory end-of-run check ([policy.md](policy.md) section 7) |
| `## Background` | no | task text |
| `## Dependencies` | no | ignored |
| `## Implementation Approach` | no | task text |
| `## Reference Documentation` | no | listed paths are added to the non-task-artifact allowlist |
| `## Metadata` | no | ignored |

### 1.2 agent-sop SOP (`format: sop`)

Any file whose name ends in `.sop.md`, using the sections in agent-sop's `spec/agent-sops-specification.md`:

| Section | Required by KrewKal | Used for |
|---|---|---|
| `# <title>` (first level-1 heading) | yes | `task.title` |
| `## Overview` | yes | task text |
| `## Steps` | yes | task text; each `###` step heading is a criterion for the advisory end-of-run check |
| `## Parameters` | no | task text |
| `## Examples`, `## Troubleshooting` | no | ignored |

### 1.3 Detection and refusal

1. If the file name ends in `.sop.md`, the format is `sop`.
2. Otherwise, if the first level-1 heading starts with `# Task:`, the format is `code_task`.
3. Otherwise `run start` fails with `task_invalid` and a message naming the two formats and the required sections.

A missing required section fails with `task_invalid` and names every missing section, both in `problems` and in the error message the CLI prints. Section names match exactly after trimming trailing spaces; the comparison is case-sensitive.

## 2. Front matter

The file may start with a YAML front-matter block between two `---` lines. Only the top-level `krewkal` key is ours. Other keys are ignored, so the same file can carry front matter for other tools.

```markdown
---
krewkal:
  version: 1
  scope:
    write: ["src/validators/**", "tests/validators/**"]
    scratch: ["build/review/**"]
  freeze: false
  egress: ["pypi.org", "files.pythonhosted.org"]
  channels: ["board"]
  caps:
    max_agents: 4
    max_posts_per_agent: 60
  deadline: 2h
---
# Task: Create Email Validator Function

## Description
Create a function that checks whether a string is a valid email address.

## Technical Requirements
1. Accept a string and return a boolean.

## Acceptance Criteria
1. "user@example.com" returns true; "user@" returns false.
```

`## Description`, `## Technical Requirements` and `## Acceptance Criteria` are required in every code task (section 1.1). Without them `run start` fails with `task_invalid`, and the message names each missing section, for example `the task file is not valid: missing section: Description; missing section: Technical Requirements (a code_task task file needs ## Description, ## Technical Requirements, ## Acceptance Criteria)`.

| Field | Type | Meaning | Default when missing |
|---|---|---|---|
| `version` | `1` | format version; required if `krewkal` is present | none |
| `scope.write` | list of workspace-relative globs | paths agents may create, change or delete. Writes elsewhere hit `builtin.scope` | `policy.defaults.scope.write` (default `["**"]`) |
| `scope.scratch` | list of workspace-relative globs, at most 16 | extra paths agents may write for scratch output (fresh clones, mutated copies, generated checks), allowed in addition to `scope.write`. Each glob must lie inside the policy's `defaults.scope.write` or `defaults.scope.scratch`. The `builtin.scope` deny message names these globs. The system temporary directory is never a default | `policy.defaults.scope.scratch` (default `[]`) |
| `freeze` | bool | `true` turns on `builtin.freeze`: destructive commands (recursive deletes, `DROP`, `TRUNCATE`, migration commands, `git push --force`, `git reset --hard`, `git clean`) are denied in enforce mode | `policy.defaults.freeze` (default `false`) |
| `egress` | list of host patterns | hosts agents may reach through hooked network tools and recognised commands | `policy.defaults.egress` (default empty: no egress) |
| `channels` | subset of `board`, `claude_send_message` | sanctioned agent-to-agent channels; `board` is always allowed | `["board"]` |
| `caps` | object | run limits ([run.md](run.md)) | `policy.defaults.caps` |
| `deadline` | `<n>m` or `<n>h` | run length from start | `policy.defaults.deadline` (default `2h`; the starter policy sets `8h`) |

### 2.1 The task file can only tighten the policy

The task file usually sits in the workspace, where agents can edit it. So:

- Each cap and the deadline are clamped to the policy's `limits` maxima. A value above the maximum is lowered and the start prompt says so.
- Each `egress` host must match the policy's `egress.permitted` list. A host outside it fails `run start` with `task_invalid`.
- `scope`, `freeze` and `channels` narrow what the policy allows; they never widen it.
- The person sees the resolved values (title, hash prefix, scope, egress, caps, deadline, freeze) in the human-presence prompt before the run starts.

## 3. Hashing and change detection

- `task.sha256` is SHA-256 over the raw file bytes, front matter included, read once at `run start`.
- The daemon re-hashes the file when it handles a `done` post, on `run status` and at most once a minute during a run. A different hash raises the `builtin.task_file_changed` alert (severity `medium`, records old and new hash). The run keeps using the start-time content and limits.

## 4. Task id

`task_id` is `task_` plus the first 12 hex characters of SHA-256 over the file's workspace-relative POSIX path (UTF-8). It is stable across edits to the file. Every post must carry the run's `task_id` ([post.md](post.md)).

## 5. Limits and safety checks

- At most 256 KiB, UTF-8. Larger files or invalid UTF-8 fail with `task_invalid`.
- The file is checked by the safety checks before the run starts. Invisible or bidirectional control characters (Unicode category Cf, outside a small allowlist such as the zero-width joiner inside emoji sequences) fail with `task_invalid`. Injection-pattern hits do not fail the start; they are shown in the start prompt and recorded.
- YAML is parsed with a safe loader: no tags, no anchors or aliases, at most 64 KiB of front matter.

## 6. Acceptance checks

- The agent-sop example "Create Email Validator Function" parses as `code_task` with its title.
- A `.sop.md` file without `## Steps` fails with `task_invalid` naming `Steps`.
- Front matter with an unknown key under `krewkal` fails validation.
- A cap above the policy maximum is clamped, and the clamp appears in the start summary.
- An `egress` host outside `egress.permitted` fails the start.
- Editing the file during a run raises `builtin.task_file_changed` and does not change `run.task.sha256`.
- `krewkal run start` with no task file writes the default task (section 7) and starts a run whose limits equal the policy defaults.

## 7. Default task

`krewkal run start` with no task file writes one and starts the run on it ([ADR 0023](../adr/0023-default-task-and-pinned-box-launcher.md)). It is an ordinary task file: the daemon reads, hashes and checks it as sections 1 to 5 say. Built in `krewkal.cli.default_task`.

- **Precondition.** The workspace has an applied policy. Without one the CLI writes nothing and fails with `policy_unapproved`.
- **Path.** `.krewkal/tasks/default-<12 hex>.code-task.md` in the workspace, where the hex is the start of the SHA-256 of the file content. A file that already has that name and the same content is reused. A file with that name and other content is never overwritten: `run start` fails with `task_invalid` and names it.
- **Front matter.** None. Scope, scratch, egress, caps, deadline, freeze and channels are the policy defaults (section 2), and every rule keeps the mode the policy sets.
- **Title.** `<repo> on <branch>`: the git top-level folder name, else the workspace folder name; the current branch, left out outside git or on a detached HEAD. Control and invisible characters become spaces; each name is cut to 80 characters.
- **`--task "<one line>"`.** Becomes the title, the goal line in `## Description` and the single item under `## Acceptance Criteria`. One line of printable text, at most 300 characters; anything else is a usage error (`invalid_params`). A task file and `--task` together are a usage error.
- **Sections.** `## Description` (the goal and the workspace), `## Technical Requirements` (change files only inside the workspace; coordinate through the board), `## Acceptance Criteria`. An HTML comment above the title says the file was generated and how to replace it.
- **Notice.** The CLI says on stderr that it used a default task, names the file, says the limits come from the policy defaults, and, without `--task`, that the off-task drift rule has little task text to compare posts with.
- Agents cannot change the file during a run: writes to `.krewkal/` are denied by `builtin.self_protection` ([policy.md](policy.md)).
