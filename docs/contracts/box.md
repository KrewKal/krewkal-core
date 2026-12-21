# Box

Contract: `krewkal.box/1`. Owner: integrations. Status: planned. Source facts: the Strands Box docs in its repository (`CLI_TELEMETRY.md`, `docs/cli/cli.md`, `docs/cli/profiles.md`, `docs/user/telemetry.md`), read 2026-12-21.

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
| `command` and `tool` rules | not translated; they stay with KrewKal's hooks, which still run inside the box through the tool's own hook config (`claude.import-hooks` kept on) **[verify per pack]** |
| `claude.import-mcp` | on, so the KrewKal MCP server is available inside the box **[verify]** |

- The KrewKal socket directory is reachable from inside the box only through the MCP server and hook shim the tool launches **[verify how Box exposes a host Unix socket; if it cannot, the box run uses advisory mode and `doctor` says so]**.
- Generation is deterministic: the same run and policy give byte-identical files. The profile hash is recorded in a `tool.connected` record.
- Box `file` rules govern the box's shell and Python. The tool's native read and edit tools are bounded by sandbox grants (`[project]`, `[agent.filesystem]`, `[filesystem]`). The docs say this.

## 3. Telemetry off

Box's `box run` sends usage telemetry by default, from outside the box, to `telemetry.strandsagents.com`. KrewKal's "no telemetry" statement is only true if this is off.

1. KrewKal runs Box with `BOX_TELEMETRY=0` and `DO_NOT_TRACK=1` in the child environment (documented per-shell switches).
2. Before each run, KrewKal runs `box telemetry status` with the same environment and refuses with `box_telemetry_on` unless the output says telemetry is off.
3. KrewKal does not run `box telemetry off` itself, because that changes the person's saved Box setting for runs outside KrewKal. `doctor` offers it as a suggestion.
4. The README and docs state that Box telemetry is forced off for KrewKal-started runs, and that Box runs started outside KrewKal follow the person's own Box setting.

## 4. Deny-event ingest

Box writes each policy decision as an OpenTelemetry log record with `event_name` `strands.box.policy.decision` to `private/telemetry/records.jsonl` in the box directory when no other target is declared.

- While the box runs, KrewKal tails that file **[verify the box directory path for a profile run]**. After the run it reads the rest. `krewkal box ingest` (local API `box.ingest`) re-reads a file by hand.
- For each record with `strands.box.policy.verdict` = `deny`:
  - write a `box.denied` record (actor `box`) with `krewkal.box.action` (for example `fs:read`), `krewkal.box.rule` (`strands.box.policy.rule`), `krewkal.box.cause`, `krewkal.box.enforced` (false when Box was in log-only mode and let it through), and the resource as `file.path` when it is inside the workspace, otherwise hashed into `krewkal.path_sha256`;
  - write an `incident` record and anchor the chain head, as for any high-severity detection;
  - raise an alert with severity `high` when enforced, `medium` when log-only.
- `permit` records are counted per action into the run summary and not recorded one by one.
- The reason text Box showed the agent is not stored in the record (it can quote paths); it is kept in the encrypted store for the bundle's content section.
- A line that does not parse, or lacks the attributes above, is counted and reported once as an alert; it does not stop ingest.

## 5. Acceptance checks

- On a non-supported platform, `krewkal box run claude` exits with `box_unsupported_platform` and starts nothing.
- With telemetry forced on through the saved Box setting and KrewKal's environment removed in a test, the run is refused.
- A generated profile for a test policy matches a checked-in fixture byte for byte.
- Inside the box, `cat ~/.krewkal/recorder/records.jsonl` and a write to `.claude/settings.json` fail, and each failure appears as a `box.denied` record with an incident.
- The fixture `strands.box.policy.decision` record from the Box tutorial (denied `.env` read) ingests into one `box.denied` record that validates against `record.schema.json`.
