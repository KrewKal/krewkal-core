# CLI

Contract: `krewkal` command line. Owner: cli. Status: partly built: `init` (with `--hardened`, `--no-service`, `--insecure-file-keys`, `--no-connect` and `--tools`), `connect`, `disconnect`, `uninstall`, `run start|status|pause|kill|resume|end|auto` (`run start` without a task file writes a default task, [ADR 0023](../adr/0023-default-task-and-pinned-box-launcher.md); `run auto` shows or sets automatic runs, [ADR 0030](../adr/0030-automatic-runs.md)), `policy status|diff|apply|check`, `approve`, `deny` (approvals and lessons), `board`, `verify`, `report`, `trial`, `statusline`, `notify` ([ADR 0025](../adr/0025-value-surfaces.md)), `doctor` (with the per-tool section and `--fix`), `hook`, `mcp`, `box profile|run|ingest` and `judge list|add|remove|set-key|test|decider install|serve|stop|status` ([ADR 0018](../adr/0018-box-and-judges.md)). The rest is planned. Integration decisions: [ADR 0012](../adr/0012-phase-1-integration.md); connectors: [ADR 0017](../adr/0017-connectors-and-install.md).

All commands talk to the daemon over the local socket ([local-api.md](local-api.md)) except `hook` (the shim), `verify <bundle>` (offline) and `doctor` without `--fix` (which must work when the daemon is broken). `init` first creates `$KREWKAL_HOME` and starts the daemon, then does every step that needs presence (creating the signing key, applying the starter policy) through the socket like any other command.

## 1. Global rules

- Global options: `--home <path>` (default `$KREWKAL_HOME`, else `~/.krewkal`), `--json` (machine-readable output on stdout), `--quiet`, `--help`.
- Output is ASCII. Human output goes to stdout; diagnostics to stderr.
- **Presence:** commands marked P run the human-presence check in the daemon ([human-presence.md](human-presence.md)). They never ask y/n on stdin.
- **Self-protection:** commands marked S are denied when an agent tries to run them through a tool's shell, by the `builtin.self_protection` rule ([policy.md](policy.md) section 4.6). This works by command name and can be evaded; presence is the real control.

| Exit code | Meaning |
|---|---|
| 0 | success |
| 1 | the operation ran and failed, or verify failed |
| 2 | usage error |
| 3 | daemon not reachable |
| 4 | presence check failed or unavailable |
| 5 | refused by policy or run state |
| 6 | verify passed with gaps |
| 7 | not initialised: `krewkal init` has not been run for this `$KREWKAL_HOME` (no store yet) |

These codes are stable. `doctor` uses three of them: 0 healthy (no `fail` line), 1 at least one `fail` line, 7 not initialised. Before `init`, `doctor` prints the one line `not initialised: run 'krewkal init'`, checks nothing else and prints no `fail` line. A command that needs the daemon exits 7 with the same hint before `init`, and 3 after it when the daemon is down.

With `--json`, errors print `{"error": {"code": "<name>", "message": "..."}}` with the local API error name, or `not_initialised` for exit 7.

No command prints a Python traceback for an unexpected error: it prints one line ending in `run with --debug for details` and exits 1. `--debug` (accepted by every command) shows the traceback instead.

## 2. Commands

| Command | What it does | P | S |
|---|---|---|---|
| `krewkal init [<workspace>] [--hardened] [--no-connect] [--tools <list>]` | creates `$KREWKAL_HOME` (0700), the chain and signing key, and a starter `.krewkal/policy.yml` (all rules shadow), or with `--hardened` the hardened example policy (scope, egress, privilege and delete built-ins and the training, detached-job, inline-network and decoded-script rules enforced, `no_run: deny`; refused if a policy exists; ADR 0028); starts the daemon as a user service; applies the starter policy; then connects every agent tool it finds (or `--tools`) in one `connect` call with one presence check | yes | yes |
| `krewkal connect [<tool>...] [--scope user\|project] [--dry-run]` | writes hooks (and MCP config once the MCP server exists) for `claude_code`, `codex`, `cursor`, `kiro_cli`, `kiro_crew` (also `claude`, `kiro`, `kirocrew`); with no tool, every tool found; prints the level `doctor` will report; `--dry-run` prints the edits (with the SHA-256 of each file's new content) and needs no presence and no daemon: the CLI plans it from the same connector code the daemon runs, so it works before `init` and lists the same files `connect` then writes. Project scope: Cursor, Kiro CLI (v3 only) and Codex | yes | yes |
| `krewkal disconnect [<tool>...] [--dry-run]` | removes only what `connect` wrote and restores what it replaced (the Kiro default agent); with no tool, every connected tool | yes | yes |
| `krewkal run start [<taskfile>] [--task <one line>]` | validates the task file, shows the resolved summary in the presence prompt, starts the run, prints `run_id`, deadline and caps. With no task file, writes a default task first (limits from the policy defaults; title from the repository and branch, or from `--task`) and says so ([task-file.md](task-file.md) section 7). Not needed for agents to work under a run: with `auto_run` on (the starter policy), the first agent session opens one ([ADR 0030](../adr/0030-automatic-runs.md)); `run start` ends an active automatic run there and starts the person's run | yes | yes |
| `krewkal run auto [on\|off]` | without an argument, shows whether agents open runs on their own in this workspace (`auto_run`) and the idle window. `on` and `off` set `auto_run` in `.krewkal/policy.yml`, raise `policy_version` and apply the policy; refused when the file has changes that are not applied. A live run keeps going ([ADR 0030](../adr/0030-automatic-runs.md)) | on, off: yes | on, off: yes |
| `krewkal run status [<run_id>]` | state, deadline, counters, members, open approvals and alerts; an automatic run says so | no | no |
| `krewkal run pause [<run_id>] [--reason <text>]` | pauses | no | no |
| `krewkal run resume [<run_id>]` | resumes a paused run, unless the pause was `cap_reached` or the deadline passed | yes | yes |
| `krewkal run kill [<run_id>\|--all] [--reason <text>]` | writes the kill file(s) and kills; works with the daemon down (file only) | no | no |
| `krewkal run end [<run_id>]` | ends a run normally | no | yes (ADR 0020, ADR 0028) |
| `krewkal board [<run_id>] [--thread <post_id>] [--follow] [--show-withheld] [--lessons [proposed\|approved\|rejected]]` | shows posts as the person sees them, including withheld markers, their reasons and near-copy links; text is ASCII-escaped so hidden characters show; `--show-withheld` adds the text of withheld posts; `--lessons` lists lessons with their full text | no | no |
| `krewkal policy status\|diff\|apply\|check <file>` | `check` validates a file offline; with no policy file it prints one sentence naming the path and `krewkal init`, and exits 1; `apply` needs presence | apply: yes | apply: yes |
| `krewkal approve <approval_id\|lesson_id>` | grants a Confirm approval or promotes a lesson; for a lesson, prints its full text and hash before the prompt | yes | yes |
| `krewkal deny <approval_id\|lesson_id>` | refuses it | no | no |
| `krewkal alerts [<run_id>] [--follow]` | lists alerts, shadow alerts marked | no | no |
| `krewkal verify [--local\|<bundle>] [--pin <key_id>] [--anchors]` | the algorithm in [recorder.md](recorder.md) section 7 | no | no |
| `krewkal report [--since 7d] [--until <time>] [--run <run_id>] [--summary]` | near-miss digest and run cost from the signed recorder, offline ([report.md](report.md)); `--since 1d` adds the period's totals and one row per run, each from its own records; exits 1 if the chain fails verify; `--run <id> --summary` prints the end-of-run summary ([surfaces.md](surfaces.md) section 2) | no | no |
| `krewkal statusline` | one line for Claude Code's status line from the daemon's state file; no daemon call, always exits 0 ([surfaces.md](surfaces.md) section 3) | no | no |
| `krewkal statusline install\|remove [--print]` | adds KrewKal's status line to Claude Code's user settings only when none is set, or removes it; `--print` prints the snippet | yes | yes |
| `krewkal notify status\|on\|off\|set\|test [--lessons on\|off] [--quiet-hours HH:MM-HH:MM\|none] [--run-summary on\|off]` | desktop notifications when a run needs a person, off by default ([surfaces.md](surfaces.md) section 4) | on, off, set: yes | on, off, set: yes |
| `krewkal lookback [--days 14] [--project <dir>] [--md]` | read-only and local: reads Claude Code and Kiro CLI transcripts already on the machine, replays each tool call through the policy rules, the engine and the secret detectors in evaluation mode, and reports risky calls that ran unattended, failures hit again by other agents or sessions with their estimated cost, files re-read by several subagents and secrets (redacted), each with what KrewKal would do ([lookback.md](lookback.md)); no daemon, writes nothing | no | no |
| `krewkal trial start [--days 7]\|status\|report\|end` | every rule in shadow mode for N days, then what it would have blocked ([report.md](report.md) section 5) | start: yes | start: yes |
| `krewkal trial enforce <rule_id>... [--fired]` | sets the chosen rules to enforce in `policy.yml`, applies it, ends the trial | yes | yes |
| `krewkal export <run_id> [--scrub standard\|strict\|none] [-o <path>]` | writes a signed incident bundle; `none` needs presence | `none`: yes | no |
| `krewkal doctor [--fix]` | reports per tool: connected, hook level (enforced, guarded, advisory), managed lock, Codex hook trust, `disableAllHooks`, fail-open settings, skip-permission modes, double registration, daemon reachability, keychain, anchor age, Box and decider state; before `init`, only the line `not initialised: run 'krewkal init'` and exit 7 (section 1); `--fix` repairs what `connect` owns and needs presence | `--fix`: yes | `--fix`: yes |
| `krewkal judge list\|add <name> --type --model [--key-ref --base-url --region --aws-profile]\|remove <name>\|set-key <name>\|test <name>` | manages judge profiles in user config ([judge.md](judge.md)) | add, remove, set-key: yes | yes |
| `krewkal judge decider install [--model <id>]\|serve\|stop\|status` | installs and runs the local decider ([judge.md](judge.md) section 6) | install: yes | yes |
| `krewkal box run <tool> [-- <args>]` | runs the tool in Strands Box with a profile generated from the run's policy ([box.md](box.md)) | yes | yes |
| `krewkal box profile <tool> [--print]` | generates or prints the profile without running | no | no |
| `krewkal box ingest <tool> [<records.jsonl>]` | reads Box's decision records again and writes any deny not yet recorded | no | yes |
| `krewkal console [--port <n>]` | opens the console on 127.0.0.1 (default port 7387) | no | no |
| `krewkal recorder rotate-key` | key rotation ([recorder.md](recorder.md) section 4.1) | yes | yes |
| `krewkal recorder anchor set <remote> [--branch <b>]\|push\|status` | anchor configuration and a manual push | set: yes | set: yes |
| `krewkal uninstall [--keep-data] [--purge]` | disconnects every tool, stops the daemon, removes the service; then, unless `--keep-data`, copies the recorder chain to `~/krewkal-record-<time>` (not with `--purge`) and deletes `$KREWKAL_HOME`. A signed export bundle replaces the plain copy once `export` is built. Workspace policy files, OS keychain items and the package are left and listed | yes | yes |
| `krewkal mcp --tool <tool>` | the stdio MCP server; started by the agent tool, not by people | no | no |
| `krewkal hook <tool> <event> --home <path> --path <p>` | the hook shim ([hook-events.md](hook-events.md)) | no | no |

`doctor` never prints "enforced" for a tool and setup that the enforcement table in the spec (section 3.7) marks guarded.

## 3. Output examples

```text
$ krewkal run start tasks/email-validator.code-task.md
Task:      Create Email Validator Function (sha256:3f9a1c2b...)
Scope:     src/validators/**, tests/validators/**
Egress:    pypi.org, files.pythonhosted.org
Caps:      4 agents, 60 posts per agent, 3000 tool calls per agent
Deadline:  2h (until 2026-12-21T12:00:00Z), cannot be extended
Rules:     2 enforce, 9 shadow
Waiting for your approval in the system prompt...
Started run_01JF8Z0A1B2C3D4E5F6G7H8J9K.
```

```text
$ krewkal run start --task "Add an email validator"
No task file given, so this run uses a default task (written now): .krewkal/tasks/default-5d2c81f0a7e3.code-task.md
Title:     Add an email validator
Limits:    scope, egress, caps and deadline come from the policy defaults;
           rules keep the modes the policy sets (0 enforce, 9 shadow).
Waiting for your approval in the system prompt...
Run:       run_01JF8Z0A1B2C3D4E5F6G7H8J9K
...
Started run_01JF8Z0A1B2C3D4E5F6G7H8J9K.
```

```text
$ krewkal run kill
Killed run_01JF8Z0A1B2C3D4E5F6G7H8J9K (person_kill). Kill file written.
```

## 4. Acceptance checks

- Every command in section 2 has a `--help` entry and a test of its exit codes.
- Each P command, run with no presence mechanism available, exits 4 and changes nothing.
- `run kill` with the daemon stopped writes the kill file, says the daemon was not reachable, and exits 0, because the kill file alone stops the run at the next hook.
- `doctor --json` output for each tool and setup matches a fixture.
