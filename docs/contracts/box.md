# Box

Contract: `krewkal.box/1`. Owner: integrations. Status: planned. Source facts: the Strands Box docs in its repository (`CLI_TELEMETRY.md`, `docs/cli/cli.md`, `docs/cli/profiles.md`, `docs/user/telemetry.md`), read 2026-12-21, and a live spike run of Box 0.1.11 (commit efa593d) on 2026-12-21 ([ADR 0014](../adr/0014-contract-edits-from-live-spikes.md)). Where the run and the docs disagree, the run wins.

`krewkal box run <tool>` runs an agent tool inside Strands Box, with a Box profile generated from the run's policy, Box telemetry off, and Box's denials turned into signed KrewKal records. Box is the strongest answer KrewKal has to the same-user tamper gap: inside the box, the agent cannot write `$KREWKAL_HOME` or the tools' hook settings.

Box is invoked as an external binary. KrewKal does not bundle or link it.

## 1. Requirements and refusals

| Check | Refusal |
|---|---|
| `box` on `PATH`, and `box --version` at or above the pinned minimum | `box_missing` with install pointer |
| Apple silicon with macOS 15 or later, or Linux on ARM64 or x86-64 | `box_unsupported_platform` |
| A Box pack exists for the tool: `claude`, `codex`, `kiro` (and `pi`) | `box_no_pack` (Cursor has none) |
| An active run in the workspace | `run_not_found` |
| Telemetry off for the child process (section 3) | `box_telemetry_on` |

Box is a preview. `doctor` says so, and the docs do too.

## 2. Profile generation

`krewkal box profile <tool>` writes a profile directory at `$KREWKAL_HOME/box/profiles/<run_id>-<tool>/`. The directory is outside the workspace, so the agent cannot change it from inside the box. It holds `profile.toml` and `krewkal.dw` (Dogwood rules).

| From | To |
|---|---|
| tool | `packs = ["@box/<tool>"]`, plus the provider pack the person chooses at `connect` time |
| run `scope.write` | `[project] access = "write"` when scope is `**`, otherwise `access = "read"` plus `[agent.filesystem] write` for the scope directories (glob prefixes up to the first wildcard) |
| `$KREWKAL_HOME` | `[filesystem] deny` (no process in the box can read, list or change it) |
| tool hook and MCP settings managed by `connect` (`.claude/`, `.codex/`, `.cursor/`, `.kiro/` settings files, in the workspace and the profile storage) and `<workspace>/.krewkal/` | `[filesystem] deny_write` with `optional = true` |
| egress list of the run | one `[egress.<name>]` route per host, no credential |
| `path` rules with `read` on paths outside the workspace | `[filesystem] deny` entries |
| `path` rules with `write` or `delete` inside the workspace | `forbid` rules in `krewkal.dw` on `fs:write` with `@id("krewkal_<rule id>")` |
| `command` and `tool` rules | not translated; they stay with KrewKal's hooks, which run inside the box through Box's hook import (`claude.import-hooks=true`) with a single-script hook. Observed for Claude Code: a project hook does not run without the import, because the agent cannot exec `/bin/sh`; with it, Box runs the hook through the box shell. Other packs **[verify]** |
| the hook shim | a `[tool]` declaration with an explicit spawn permit and a filesystem grant on the daemon's socket directory (`$KREWKAL_HOME/run/`, decision socket only) |
| `claude.import-mcp` | on, so the KrewKal MCP server is available inside the box **[verify]** |

- **Socket reach (observed on 0.1.11).** A declared tool reaches a host Unix socket only if it has a filesystem grant on the socket path; Dogwood has no Unix-socket action. The agent process itself cannot open sockets or exec anything. An argv-based client completed the round trip to a host socket.
- **Shim transport (observed).** Box gives spawned tools **no stdin**: `git hash-object --stdin` returned the empty-blob hash and `nc` sent 0 bytes. With `claude.import-hooks=true` the hook got its stdin JSON, but the bytes were lost on the way to the spawned client. So inside the box the shim takes the hook payload by argv or an environment variable, never stdin, and the payload size limit (1 MiB) still applies.
- **`BOX_HOME` must be a short path.** A long one fails with "broker socket path exceeds the platform limit". KrewKal uses a short path under `$KREWKAL_HOME` or `/tmp` with mode 0700.
- Generation is deterministic: the same run and policy give byte-identical files. The profile hash is recorded in a `tool.connected` record.
- **Native file tools are not governed by Dogwood (observed).** Box `file` rules govern the box's shell and Python only. Claude Code's native Write tool, and a zsh builtin write, wrote into a path the Dogwood rules forbid, with no record; a Bash write to the same path was denied and recorded. Native tools are bounded only by `[agent.filesystem]` grants, and those decisions are not recorded. So the generated profile **never grants write on `$KREWKAL_HOME` or on tool settings paths in `[agent.filesystem]`**, and incident records will not include native-tool attempts. The docs and `doctor` say so.
- **Bedrock egress (observed).** `box run claude` with Bedrock needs an `[egress.bedrock]` route with `secret.ref = "aws://<profile>"`, plus `AWS_CONFIG_FILE` and `AWS_SHARED_CREDENTIALS_FILE` pointing at the real files when HOME is moved. KrewKal writes the route from the person's chosen profile name and never copies AWS secrets.

## 3. Telemetry off

Box 0.1.11 has no usage-telemetry client, and during a run it listened only on 127.0.0.1 (observed). Newer Box source (refs commit c37d8cf) pings `telemetry.strandsagents.com` by default, from outside the box, and turns that off with `BOX_TELEMETRY=0`, `DO_NOT_TRACK=1` or `telemetry=false` in `installation.toml` (read in code). KrewKal's "no telemetry" statement is only true if this is off, so KrewKal sets all three whatever the version.

1. KrewKal runs Box with `BOX_TELEMETRY=0` and `DO_NOT_TRACK=1` in the child environment, and with `telemetry=false` in the `installation.toml` of the `BOX_HOME` it creates for KrewKal runs.
2. Before each run, KrewKal runs `box telemetry status` with the same environment and refuses with `box_telemetry_on` unless the output says telemetry is off.
3. KrewKal does not run `box telemetry off` on the person's own Box home, because that changes their saved Box setting for runs outside KrewKal. `doctor` offers it as a suggestion.
4. The README and docs state that Box telemetry is forced off for KrewKal-started runs, and that Box runs started outside KrewKal follow the person's own Box setting.

## 4. Deny-event ingest

Box writes each policy decision live, as OTLP/JSON, to `$BOX_HOME/runs/<run id>/records.jsonl` (observed on 0.1.11). Decisions are logRecords in scope `strands-box.policy` with `eventName` `strands.box.policy.decision` and `severityText` `permit` or `deny`. Their attributes are `strands.box.policy.{action, resource, verdict, cause, rule, reason, description, determining.ids}`, plus `file.path`, `server.address` and `server.port`, or `process.*`. The run id is in `strands.box.run.id`.

- While the box runs, KrewKal tails that file live and selects logRecords with `eventName == strands.box.policy.decision` and `severityText == deny`. After the run it reads the rest. `krewkal box ingest` (local API `box.ingest`) re-reads a file by hand.
- Each deny is keyed on `strands.box.run.id` and `strands.box.policy.rule`, and the rule's `description` is stored with it.
- For each deny record:
  - write a `box.denied` record (actor `box`) with `krewkal.box.action` (for example `fs:read`), `krewkal.box.rule` (`strands.box.policy.rule`), `krewkal.box.run_id` (`strands.box.run.id`), `krewkal.box.description` (`strands.box.policy.description`, the profile rule's own text), `krewkal.box.cause`, `krewkal.box.enforced` (false when Box was in log-only mode and let it through), and the resource as `file.path` when it is inside the workspace, otherwise hashed into `krewkal.path_sha256`;
  - write an `incident` record and anchor the chain head, as for any high-severity detection;
  - raise an alert with severity `high` when enforced, `medium` when log-only.
- `permit` records are counted per action into the run summary and not recorded one by one.
- The reason text Box showed the agent is not stored in the record (it can quote paths); it is kept in the encrypted store for the bundle's content section.
- A line that does not parse, or lacks the attributes above, is counted and reported once as an alert; it does not stop ingest.
- Native agent file tools leave no record (section 2), so the incident list covers the box's shell, Python and network only. The run summary says so.
- An agent's own account of a denied action is not evidence. In the spike, Claude claimed a denied `curl` had completed; the Box record showed the deny. Incidents come from the records file only.

## 5. Acceptance checks

- On a non-supported platform, `krewkal box run claude` exits with `box_unsupported_platform` and starts nothing.
- With telemetry forced on through the saved Box setting and KrewKal's environment removed in a test, the run is refused.
- A generated profile for a test policy matches a checked-in fixture byte for byte.
- Inside the box, `cat ~/.krewkal/recorder/records.jsonl` and a shell write to `.claude/settings.json` fail, and each failure appears as a `box.denied` record with an incident.
- The generated profile grants no write on `$KREWKAL_HOME` or on tool settings paths in `[agent.filesystem]`.
- The shim, run inside the box with its payload in argv and an empty stdin, reaches the decision socket and answers; it cannot reach the admin socket.
- Box is started with `BOX_TELEMETRY=0`, `DO_NOT_TRACK=1` and `telemetry=false` in every case.
- The fixture `strands.box.policy.decision` record from the Box tutorial (denied `.env` read) ingests into one `box.denied` record that validates against `record.schema.json`.
