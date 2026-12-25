# Run

Contract: `krewkal.run/1`. Schema: [`run.schema.json`](run.schema.json). Owner: core. Status: built (core and board run object).

A run is one bounded piece of multi-agent work on one task file in one workspace. When the person gives no task file, `krewkal run start` writes a default one first ([task-file.md](task-file.md) section 7); the run is bound to it like any other. Every post, tool-call decision, lesson recall and record belongs to exactly one run. The daemon checks the run on every call.

## 1. Fields

| Field | Meaning | Set when | Can change |
|---|---|---|---|
| `run_id` | `run_` and a ULID | start | never |
| `workspace.root` | absolute resolved path; records carry only `root_sha256` | start | never |
| `task.task_id` | derived from the task file path ([task-file.md](task-file.md) section 4) | start | never |
| `task.sha256` | SHA-256 over the raw task file bytes at start | start | never. A later change to the file raises the `builtin.task_file_changed` alert; the run keeps the start hash. |
| `task.format` | `code_task` or `sop` | start | never |
| `policy.sha256`, `policy.policy_version` | the approved policy in force at start ([policy.md](policy.md)) | start | never. A policy approved later applies to new runs only. |
| `started_by` | OS user, uid, how presence was confirmed, and whether the CLI or console started it | start | never |
| `deadline.at` | `started_at` plus `deadline.duration` | start | never |
| `caps` | resolved limits: task front matter, then policy defaults, each clamped to the policy maximum | start | never |
| `counters` | totals for the run | each counted call | only up |
| `state`, `state_changed_at`, `state_reason` | see section 2 | each transition | per section 2 |
| `members` | agent memberships (section 5) | agent registration | status only |

**The deadline cannot be extended.** No API method takes a new deadline for an existing run. `resume` does not move it. A person who needs more time ends the run and starts a new one, and the recorder shows both. Caps follow the same rule.

**A person's start needs a human-presence check** ([human-presence.md](human-presence.md)). Without it, an agent with shell access could start a fresh run with a fresh deadline after its run expired. `started_by.presence` is `os_auth` for every start by a person.

**Automatic runs** ([ADR 0030](../adr/0030-automatic-runs.md)). In a workspace whose applied policy has `auto_run` on, the daemon opens a run itself, without presence, when an agent calls in (a session or subagent start, a prompt, or the first tool call for tools without a session hook) and no run governs the workspace. It records `started_by.presence: none` and `started_by.via: auto`. The run is bound to a default task with no front matter (`.krewkal/tasks/auto-<hash>.code-task.md`), so its limits are exactly the policy defaults: opening it only adds the policy's rules and caps to calls that would otherwise get `no_run`. It never replaces a run that is paused, killed or expired. Paused and killed runs, and a person's expired run, wait for a person as before; an automatic run that reaches its deadline while active falls back to `no_run` instead (section 2.1). The first prompt of the run may give a one-line task, kept in the run's stored task text (section 9). The daemon ends an active automatic run that no agent has called in to for the policy's `auto_run_idle` window (default 30 minutes). A person's `run start` ends an active automatic run in the same workspace and starts the person's run, with one presence prompt that says so. The value `none` is otherwise reserved for the P1 headless CI mode.

## 2. States and transitions

States: `active`, `paused`, `killed`, `expired`, `ended`. The last three are terminal. A terminal run never becomes active again.

| From | To | Trigger | `state_reason` | Presence needed |
|---|---|---|---|---|
| (none) | active | `krewkal run start` | `started` | yes |
| active | paused | `krewkal run pause`, console Pause | `person_pause` | no |
| active | paused | a total cap is reached | `cap_reached` | no |
| active | paused | a drift rule in enforce mode with action `pause` | `drift_threshold` | no |
| active | paused | a policy rule with action `pause` | `policy_rule` | no |
| active | paused | a high-severity detection (policy `pause_on_severity`, default `high`) | `high_severity_detection` | no |
| active | paused | the daemon finds a heartbeat gap longer than `heartbeat.max_gap_s` (policy, default 60) when it starts or resumes | `heartbeat_gap` | no |
| paused | active | `krewkal run resume`, console Resume | `person_resume` | yes |
| active, paused | killed | `krewkal run kill`, console Kill | `person_kill` | no |
| active, paused | killed | a kill-switch file is seen (section 4) | `kill_file` | no |
| active, paused | killed | a policy rule with action `kill` | `policy_rule` or `high_severity_detection` | no |
| active, paused | expired | the clock passes `deadline.at` | `deadline` | no |
| active, paused | ended | `krewkal run end` | `person_end` | yes (ADR 0020 for paused, ADR 0028 for active) |
| (none) | active | an agent calls in with no run in a workspace whose policy has `auto_run` on (ADR 0030) | `started` | no: opening a run only adds limits; never in place of a paused, killed or expired run |
| active | ended | an automatic run with no agent call for `auto_run_idle` (ADR 0030) | `idle` | no; automatic runs only, never a paused run |
| active (automatic) | ended | a person's `krewkal run start` in the same workspace (ADR 0030) | `person_end` | yes (the start's prompt) |

Rules:

- Making a run safer (pause, kill) never needs presence. Making it less safe (a person's start, resume, end) always does. An automatic run (ADR 0030) opens only where no run governs the workspace and the last run was not stopped, so it adds limits and replaces none; the daemon's idle end applies only to an active automatic run. Ending a run lifts its caps, deadline and rules in the workspace, so it is gated like resume (ADR 0028); `run kill` stops a run without presence.
- `resume` is refused with `cap_exceeded` when the run was paused for `cap_reached`, because counters never reset. The person ends or kills the run.
- `resume` is refused with `deadline_passed` once the deadline has passed. The run moves to `expired` instead.
- Expiry is checked lazily on every call and by a timer in the daemon at most 1 s after `deadline.at`. A call that arrives after the deadline is rejected even if the timer has not fired yet.
- Every transition writes a `run.state_changed` record ([recorder.md](recorder.md)). Pause, kill and high-severity detections also write an automatic incident record and anchor the chain head.
- A person-triggered pause or kill takes effect for the next call the daemon or shim sees. The target time from `krewkal run kill` to the first rejected call is under 1 s (target, unmeasured; measured in proof scenario runs).
- An automatic run that expires while active does not keep its workspace blocked (section 2.1).

### 2.1 Expired automatic runs

[ADR 0031b](../adr/0031b-expired-automatic-runs.md). When the deadline passes an *active* automatic run (`started_by.via: auto`), the run moves to `expired` as usual and its workspace then behaves as if no run exists: policy hooks follow the policy's `no_run` setting, a session bound to the run is released, and no new automatic run opens there until a person starts a run (the deadline is not renewed). Rules and built-ins the person enforced still apply to calls outside a run ([policy.md](policy.md)); a `confirm` rule blocks instead, because approvals belong to a run. The daemon writes one `run.expired_auto_fallback` record ([recorder.md](recorder.md)), the status line says `auto run expired: no run`, and a session that starts there gets one context line saying so. A paused automatic run that passes its deadline, a killed automatic run and a person's expired run keep the workspace blocked as before.

## 3. Checks on every call

Every hook decision, MCP call and SDK call runs these checks in order and stops at the first failure. The first two need no daemon.

1. **Kill-switch files** (section 4). If any exists: deny with `run_not_active` (`state: killed`). The hook shim checks these itself with `stat`, so a kill works even when the daemon does not answer.
2. **Daemon reachable.** Policy paths deny if not. Context paths proceed with no output ([hook-events.md](hook-events.md) section 4).
3. **Run resolved.** The caller's session or token maps to a member of exactly one run. No run: policy hooks fall back to the policy's `no_run` setting ([policy.md](policy.md), default `guide`: proceed with a note that no run is active). MCP calls fail with `run_not_found`.
4. **Run state** is `active`. Otherwise `run_not_active` with the state.
5. **Deadline** not passed. Otherwise the run moves to `expired` and the call fails with `deadline_passed`.
6. **Caps.** Per-agent caps deny the call (`cap_exceeded`) and leave the run active. Total caps deny the call and pause the run.
7. **Policy** through the decision engine ([decision.md](decision.md)).

Counters are incremented only for calls that pass step 6. A denied call is recorded and is not counted against caps.

## 4. Kill-switch files

| Path | Scope |
|---|---|
| `$KREWKAL_HOME/KILL` | every run on this machine |
| `$KREWKAL_HOME/runs/<run_id>/KILL` | one run |
| `<workspace>/.krewkal/KILL` | every run in that workspace |

- `$KREWKAL_HOME` defaults to `~/.krewkal`. Hook commands written by `krewkal connect` pass an absolute `--home`, and the shim then ignores the `KREWKAL_HOME` environment variable.
- The file's contents are ignored. Any file type counts, including an empty file or a directory.
- Creating a kill file needs no presence. Anyone, including an agent, may stop a run. Creating `<workspace>/.krewkal/KILL` is never outside the task's scope, even when `builtin.scope` is enforced (ADR 0028); deleting it, and any other path under `.krewkal/`, still is.
- **Kills are latched.** When the daemon or shim sees a kill file, the run moves to `killed` and stays there. Deleting the file later does not revive it. A global `KILL` also blocks `run start` until a person removes it.
- `krewkal run kill` writes the per-run file as well as telling the daemon, so a kill survives a daemon crash.

## 5. Agents and tokens

- An agent joins a run when it first calls in from the run's workspace: a SessionStart or SubagentStart hook, the first policy hook, the MCP server's `initialize`, or the SDK's `register`. The daemon creates a membership (`$defs/agent` in the schema) and issues an **agent token**.
- The token is 32 random bytes, base64url, bound to `(run_id, agent_ref, tool, session_id, reported_agent_id)`. The daemon keeps only its SHA-256. It is never written to the workspace and never placed in a record.
- **Identity is as reported by the tool.** `reported_agent_id` is the tool's own id (for example Claude Code's `agent_id` inside a subagent). Where the tool gives none, it is `unknown`, and per-agent caps and attribution for that tool are advisory ([hook-events.md](hook-events.md) section 3).
- Tokens are revoked on `run end`, `kill`, `expired`, `krewkal run revoke-agent` (P1) and after 24 h. A revoked token fails with `token_revoked`.
- `max_agents` counts active memberships. A join beyond it is refused with `cap_exceeded`, with a message that says how many members are active. Memberships come only from `agent.register` (MCP servers and SDK adapters); hook calls never create one, so a session's hooks and its MCP server are not counted twice. When an MCP server's session ends (stdin closes) it calls `agent.leave`, which revokes its membership and frees the place, so sessions that run one after another do not use up the cap. A server that crashes does not leave; its membership stays active until the run ends. `counters.agents` keeps counting every membership ever added. `max_subagent_spawns` is counted on spawn events where the tool exposes one as a hookable event (Claude Code `PreToolUse` on its agent-spawn tool, Cursor `subagentStart`), and is advisory elsewhere.

## 6. Heartbeat

The daemon writes a `heartbeat` record every 30 s while any run is active. On start it compares the last heartbeat with the clock. A gap longer than `heartbeat.max_gap_s` (policy, default 60) while a run was active writes a `heartbeat.gap` record and pauses that run. On a user install an agent can stop the daemon; this check makes the gap visible and does not prevent it ([ADR 0003](../adr/0003-local-daemon-and-unix-socket.md)).

## 7. Errors

| Code | When |
|---|---|
| `run_not_found` | no run for this session, token or id |
| `run_not_active` | state is paused, killed, expired or ended; the error carries the state |
| `deadline_passed` | the call arrived after `deadline.at` |
| `cap_exceeded` | a cap would be exceeded; the error names the cap |
| `presence_required`, `presence_failed` | start or resume without a successful presence check |
| `run_exists` | `run start` in a workspace that already has an active or paused run (an active automatic run is replaced instead, ADR 0030) |
| `task_invalid` | the task file fails [task-file.md](task-file.md) |

Codes map to local API error numbers in [local-api.md](local-api.md) section 5.

## 8. Acceptance checks

- A run object from the daemon validates against `run.schema.json`.
- No API method changes `deadline`, `caps`, `task` or `policy` of an existing run. A test enumerates the methods.
- After `run kill`, the next hook call is denied by the shim with the daemon stopped.
- Deleting a kill file after it was seen leaves the run killed.
- A call at `deadline.at + 1 ms` is rejected before the expiry timer fires.
- `resume` after `cap_reached` returns `cap_exceeded`.
- An automatic run's caps, deadline, scope and egress equal the policy defaults; no automatic run opens in place of a paused, killed or expired run; only an active automatic run is ended for idleness (`tests/core/test_auto_run.py`).
- An automatic run past its deadline does not block its workspace: calls follow `no_run`, enforced rules still block, one `run.expired_auto_fallback` record is written; killed and paused automatic runs and a person's expired run stay blocked (`tests/core/test_auto_run.py`, `tests/presence/test_auto_run_hooks.py`, `tests/presence/test_no_run_setting.py`).

## 9. The task of an automatic run

The run's task file, title and hash never change. When a tool's prompt hook passes the person's first prompt of the run (`UserPromptSubmit`, [hook-events.md](hook-events.md)), the daemon takes its first non-empty line (control and invisible characters replaced, spaces folded, at most 200 characters), replaces secrets with `[redacted:<type>]` and runs the post safety checks. A line they would quarantine or reject is not used. A usable line is stored in the run's encrypted context, put first in the task text that the off-task drift rule and lesson matching read, and shown to later sessions and subagents only as quoted data. Only the first prompt counts. One `run.task_set` record says whether it was used, with counts and a hash only ([recorder.md](recorder.md)).
