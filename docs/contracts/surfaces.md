# Value surfaces: run summary, status line, notifications

Contract: `krewkal.run_summary/1` and `krewkal.statusline/1`. Owner: surfaces (`src/krewkal/surfaces/`). Status: built ([ADR 0025](../adr/0025-value-surfaces.md)): the end-of-run summary, the Claude Code status line with `statusline install|remove`, and opt-in desktop notifications for action-needed events. Not built: the weekly digest, `mark-wrong`, quieting during OS Focus or Do Not Disturb, and a status line for any tool other than Claude Code.

KrewKal shows what it did where the person already looks, and interrupts only when a person must act. Every surface says what the agents shared and learned first, then what was blocked or waited for a person, then the estimated cost.

## 1. Rules for every surface

- **Counts of records.** Every number is a count of flight-recorder records, made with the same code as `krewkal report` (`krewkal.roi.report.Collector`). `--json` output carries the record ids behind each count ([report.md](report.md) section 2.2). Nothing is estimated except cost, which is labelled `est.` and is a list-price estimate, not a bill.
- **Wording.** Blocked calls are "blocked". No surface says prevented, saved, protected or stopped an attack, and none shows a saving. Misses sit next to the hits: calls that matched rules in shadow mode and ran, and calls that waited for a person and were approved, are printed beside the blocks.
- **Zero is a valid answer.** "Nothing to report" and "no run here" are valid outputs.
- **Content-free.** No surface shows post text, lesson text, tool input, prompts or file paths. Notifications, which can show on a lock screen, carry a reason, a run id suffix and the command to type.
- **Nothing leaves the machine.**
- ASCII only.

## 2. End-of-run summary

### 2.1 When

| Run ends by | Summary |
|---|---|
| `krewkal run end` | returned with `run.end` and printed by the CLI |
| `krewkal run kill` (daemon reachable) | returned with `run.kill` and printed by the CLI |
| deadline, kill file, policy or detection kill, pause at a cap | made by the daemon's timer within about a second |
| any of the above, later | `krewkal report --run <run_id> --summary` rebuilds it from the signed chain, offline |

A run paused at a cap is summarised because it cannot be resumed ([run.md](run.md) section 3). Each run is summarised once; the daemon writes one `run.summarized` record for it (section 5). `[surfaces] run_summary = false` stops the CLI printing it; the record is still written.

The daemon keeps a tally per run, fed by every record it writes. A daemon restarted during a run reads the records of live runs back from the chain on start, so the summary covers the whole run. A run the daemon has no records of (it ended before this daemon started and no recorder was in use) has `summary: null`.

### 2.2 Text

```text
KrewKal, run run_01J... (42 min, 4 agents; ended by you)
  This run: 9 posts shared by 4 agents, 2 approved lessons recalled, 1 lesson waiting for your approval, 2 tool calls blocked, est. $1.20.
  Shared:   9 posts by 4 agents; 14 delivered to other agents in 5 inbox checks; 2 approved lessons recalled
  Lessons:  1 proposed, 0 approved, 0 rejected
  Waiting:  1 lesson for your approval  ->  krewkal board --lessons
  Withheld: 1 post kept from other agents
  Blocked:  2 tool calls (builtin.scope: 1, no-push-main: 1)
  Shadow:   3 calls matched rules in shadow mode and ran
  Asked:    1 call waited for you: 1 approved, 0 refused
  Cost:     est. $1.20 at list prices (Claude Code usage only; not a bill)
  Record:   118 records  ->  krewkal report --run run_01J...
```

Only lines with a nonzero count are printed, except `Shared` (which says "nothing posted on the board") and `Record`. The headline sentence lists, in order: posts shared, approved lessons handed to agents, lessons waiting, tool calls blocked, estimated cost; with none of these it is "This run: nothing to report." Lessons are said by how they reached agents: "N approved lessons recalled" when agents asked for them with `recall`, "N approved lessons handed to agents at session start" when the context hooks gave them (ADR 0024), and "N approved lessons handed to agents (A at session start, B by recall)" for both. In the `run.summarized` record `krewkal.summary.lessons_recalled` counts lessons given by recall only and `krewkal.summary.lessons_injected` those given at session start (before this change, `lessons_recalled` held both).

### 2.3 `krewkal.run_summary/1`

| Field | Meaning |
|---|---|
| `run_id`, `state`, `state_reason` | the run and how it ended |
| `started_at`, `ended_at`, `duration_s` | from the run's records; `duration_s` is an integer |
| `agents` | distinct agent refs that wrote records in the run |
| `memory` | the report's `memory` object for this run ([report.md](report.md) section 2.1) |
| `lessons_waiting`, `lessons_waiting_ids` | lessons kept in this run with no `lesson.promoted` or `lesson.rejected` record anywhere in the chain (ids: at most 20) |
| `blocked`, `blocked_by_rule` | distinct blocked calls and the count per rule id (`run_state` when the run state blocked them) |
| `shadow`, `asked`, `approved`, `refused` | shadow-mode matches that ran; calls that waited for a person; approvals granted and refused |
| `drift_alerts`, `caps_hit`, `box_blocked` | as in the report |
| `cost` | `cost_usd_micros` (integer), `usage_records`, `unpriced_models`, `basis` |
| `records` | records of the run, not counting `run.summarized` |
| `sections` | the report's sections with a nonzero count, with their record ids |
| `headline` | the sentence of section 2.2 |

No float appears anywhere in the document. `report --summary --json` adds `chain` (the verify summary of [report.md](report.md)).

## 3. Claude Code status line

### 3.1 What Claude Code does

Checked against the Claude Code status line and plugin reference documentation on 2026-12-23; not yet observed in a live session ([verify] on 2.1.353).

- The `statusLine` setting (`{"type": "command", "command": "...", "padding": 0}`) is read from user or project settings. The plugin manifest has no status line field, so the KrewKal plugin cannot set it.
- Claude Code runs the command when a session starts and after each new assistant message, `/compact`, a permission-mode change and similar events, debounced at 300 ms; it cancels a run still in flight when the next one starts.
- It passes session JSON on stdin, including `cwd` and `workspace.current_dir` (the same value), `workspace.project_dir`, `session_id` and `transcript_path`.
- It shows stdout only when the command exits 0; non-zero or empty output blanks the line. Multiple lines and ANSI colours are allowed; KrewKal prints one plain line.
- Workspace trust applies as for hooks, and the settings that turn off all non-managed hooks also turn off a non-managed status line.

### 3.2 `krewkal statusline`

- Reads `workspace.current_dir`, else `cwd`, from stdin (waiting at most 0.2 s), else the process working directory.
- Reads `$KREWKAL_HOME/surfaces/statusline.json` (section 3.3) and never calls the daemon. It imports only the Python standard library: `krewkal.cli.main` sends `statusline` to it before the CLI is imported, like the hook shim.
- Finds the workspace whose root holds the directory by hashing the directory and each parent (`root_sha256`, [run.md](run.md)) and matching the hashes in the file.
- Prints one line under 60 characters and exits 0, whatever happens.

| Situation | Line |
|---|---|
| active run | `krewkal  12 shared . 1 lesson waiting . 1 approval waiting . 2 blocked` (only nonzero parts, dropped from the end to fit) |
| active, nothing yet | `krewkal  run active . nothing to report` |
| paused | `krewkal  PAUSED: drift . krewkal run resume` (`krewkal run end` for a cap) |
| killed or expired | `krewkal  STOPPED: deadline . krewkal run status` |
| automatic run expired while active; the workspace now follows `no_run` ([ADR 0031b](../adr/0031b-expired-automatic-runs.md)) | `krewkal  auto run expired: no run . krewkal run start` |
| ended (kept for 12 hours) | `krewkal  run ended . 9 shared . 1 lesson waiting` |
| no run for this directory | `krewkal  no run here` |
| state file missing, daemon stopped, or its pid gone | `krewkal  daemon not running . krewkal doctor` |

`approval waiting` counts `approval.requested` records with no grant or refusal, younger than the approval lifetime (10 minutes), in an active run.

### 3.3 State file `krewkal.statusline/1`

`$KREWKAL_HOME/surfaces/statusline.json`, mode 0600 in a 0700 directory, rewritten atomically by the daemon's timer (at most every 0.25 s) when a record changed a count or a run's state, on daemon start, and with `daemon: "stopped"` on daemon stop.

```json
{"schema": "krewkal.statusline/1", "updated_at": "2026-12-23T10:00:00.000Z",
 "daemon": "running", "pid": 4242,
 "runs": [{"run_id": "run_01J...", "root_sha256": "sha256:...", "state": "active",
           "reason": "started", "changed_at": "...", "posts": 12, "lessons_waiting": 1,
           "approvals_waiting": 0, "blocked": 2}]}
```

One entry per workspace: its live run, else its latest run that ended in the last 12 hours. It holds no path. The entry for an automatic run that expired into the `no_run` fallback also has `"auto_fallback": true` (ADR 0031b).

### 3.4 `krewkal statusline install | remove [--print]`

- `install` adds `statusLine` to Claude Code's user settings file (`settings.json` in Claude Code's config directory, `CLAUDE_CONFIG_DIR` when set) **only when no `statusLine` is set**, after a presence check (action `surfaces_change`). The command is the daemon's interpreter with `-I -m krewkal statusline --home <home>`. The daemon writes the file, keeping its other keys, its mode and a symbolic link in place, with a backup, and records `tool.connected` (`krewkal.connector.action` `statusline_install`).
- When another `statusLine` is set, nothing is written and no prompt is shown: the CLI prints the command to add to the person's own script and exits 1. The check runs again inside the write, so a value set during the prompt is kept.
- `--print` prints the snippet and changes nothing (no presence).
- `remove` deletes the value only when it is KrewKal's.
- Status line setup is not part of `krewkal connect`; a person opts in with `statusline install`.

## 4. Desktop notifications

Off by default. `krewkal notify on` turns them on (presence).

| Event (record) | Shown when | Limit |
|---|---|---|
| run paused by KrewKal: `run.state_changed` to `paused` for `drift_threshold`, `cap_reached`, `policy_rule`, `high_severity_detection` or `heartbeat_gap` | `notify` | once per run and reason per 5 minutes |
| run stopped: `killed` for `kill_file`, `policy_rule` or `high_severity_detection`; `expired` | `notify` | once per run |
| `approval.requested` | `notify`, outside quiet hours | once per run per 5 minutes |
| `lesson.kept` | `notify` and `notify_lessons`, outside quiet hours | at most once an hour, batched ("3 lessons are waiting") |

At most 12 notifications an hour in all. A pause, kill or end the person made is not notified. Inside `quiet_hours` (local time, may cross midnight) only paused and stopped runs show. A hand-edited `config.toml` turns notifications off (section 6).

Delivery: macOS `terminal-notifier` if installed, else `osascript` with the text passed as arguments of a fixed `on run argv` script; Linux `notify-send`. The text is never put inside a script or a shell command. With no tool installed nothing is shown. Sending runs on its own thread with a 5 s timeout, so it never delays a decision.

Example (title, then body):

```text
KrewKal: run paused (drift)
Run ...H8J9K is waiting for you. Resume: krewkal run resume   Kill: krewkal run kill
```

`krewkal notify test` shows one test notification when notifications are on.

## 5. Record `run.summarized`

Written once per summarised run by the daemon (actor `daemon`), with integer counts only: `krewkal.summary.records`, `krewkal.summary.agents`, `krewkal.summary.posts`, `krewkal.summary.inbox_reads`, `krewkal.summary.lessons_proposed`, `krewkal.summary.lessons_waiting`, `krewkal.summary.lessons_recalled`, `krewkal.summary.lessons_injected`, `krewkal.summary.withheld`, `krewkal.summary.blocked`, `krewkal.summary.shadow`, `krewkal.summary.asked`, `krewkal.summary.cost_usd_micros`, plus `krewkal.run.state` and `krewkal.run.state_reason`. It is not counted in any tally or report section. The counts can be checked against the records with `krewkal report --run <run_id> --summary`.

## 6. User config and local API

`[surfaces]` in `config.toml` ([user-config.md](user-config.md)): `notify` (default false), `notify_lessons` (default false), `run_summary` (default true), `quiet_hours` (`HH:MM-HH:MM`). Changed by `krewkal notify on|off|set` through `surfaces.configure` with presence. When the file was edited by hand, the daemon uses the defaults (notifications off) and `surfaces.configure` refuses until the file is restored or confirmed.

| Method | Who | Presence | Params | Result |
|---|---|---|---|---|
| `surfaces.status` | cli, console | no | none | `{notify, notify_lessons, run_summary, quiet_hours, config_hand_edited, notifier, statusline}`; `statusline` is `installed`, `other`, `not_set` or `unreadable` |
| `surfaces.configure` | cli | yes (`surfaces_change`) | any of `notify`, `notify_lessons`, `run_summary` (booleans), `quiet_hours` (string or null) | the settings and `config_sha256` |
| `surfaces.statusline` | cli | yes, not for `dry_run` or when nothing would change | `{action: install\|remove, dry_run}` | `{status, changed, path, snippet}`; `status` is `would_install`, `installed`, `other_statusline`, `would_remove` or `not_set` |
| `surfaces.notify_test` | cli | no | none | `{shown, reason}` |

`run.end` and `run.kill` results gain `summary` (section 2.3, or null).

`statusline install|remove` and `notify on|off|set` are admin commands for `builtin.self_protection`.

## 7. Acceptance checks

- With the real daemon, `run.end` and `run.kill` answer with a summary; a run that passes its deadline or is paused at a cap is summarised by the timer; each gets exactly one `run.summarized` record (`tests/surfaces/test_surfaces_daemon.py`).
- With the real recorder, a daemon restarted during a run gives a summary that counts records from before the restart, and it equals the one `report --summary` rebuilds offline (`tests/surfaces/test_surfaces_recorder.py`).
- The summary leads with shared memory, keeps the record ids of every count, has no float, and contains none of the words saved, prevented, protected or attack (`tests/surfaces/test_run_summary.py`).
- The status line prints one line under 60 characters for every state, exits 0 with no state file, reads Claude Code's stdin JSON, and does not import the CLI or the daemon (`tests/surfaces/test_statusline.py`).
- `statusline install` writes only with presence, keeps the other settings, never replaces another `statusLine` and does not prompt then; `remove` removes only KrewKal's.
- Notifications are off by default, need presence to turn on, fire only for the events in section 4, respect the limits and quiet hours, and carry no path or post id (`tests/surfaces/test_notify.py`).
