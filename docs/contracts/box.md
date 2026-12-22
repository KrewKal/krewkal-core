# Box

Contract: `krewkal.box/1`. Owner: integrations. Status: built and live-tested on Box 0.1.11 with Claude Code ([ADR 0018](../adr/0018-box-and-judges.md)). Source facts: the Strands Box docs in its repository (`CLI_TELEMETRY.md`, `docs/cli/cli.md`, `docs/cli/profiles.md`, `docs/user/telemetry.md`), read 2026-12-21, and a live spike run of Box 0.1.11 (commit efa593d) on 2026-12-21 ([ADR 0014](../adr/0014-contract-edits-from-live-spikes.md)), and the live runs of the built integration ([ADR 0018](../adr/0018-box-and-judges.md), evidence in `proof/live/box-2026-12-21/`). Where a run and the docs disagree, the run wins.

`krewkal box run <tool>` runs an agent tool inside Strands Box, with a Box profile generated from the run's policy, Box telemetry off, and Box's denials turned into signed KrewKal records. Box is the strongest answer KrewKal has to the same-user tamper gap: inside the box, the agent cannot write `$KREWKAL_HOME` or the tools' hook settings.

Box is invoked as an external binary. KrewKal does not bundle or link it.

## 1. Requirements and refusals

| Check | Refusal |
|---|---|
| `box` on `PATH` (or Box's own `~/.local/bin/box` or `~/.box/packages/current/box`), and `box --version` at or above 0.1.11 | `box_missing` with install pointer |
| Apple silicon with macOS 15 or later, or Linux on ARM64 or x86-64 | `box_unsupported_platform` |
| A Box pack exists for the tool: `claude`, `codex`, `kiro` (and `pi`) | `box_no_pack` (Cursor has none) |
| An active run in the workspace | `run_not_found` |
| Telemetry off for the child process (section 3) | `box_telemetry_on` |

Box is a preview. `doctor` says so, and the docs do too.

## 2. Profile generation

`krewkal box profile <tool>` (local API `box.profile`) generates the profile for the workspace's run. Generation is a pure function of the run's task file, its approved policy and the user config: the same inputs give byte-identical files, and one hash covers them all. The hash is recorded in a `tool.connected` record by `box run`.

**Where things live (observed on 0.1.11).**

- **Box home**: `<parent of $KREWKAL_HOME>/<name>-box` (for `~/.krewkal`, `~/.krewkal-box`), mode 0700, at most 60 characters. It cannot be inside `$KREWKAL_HOME`: the profile denies that folder to the agent, and the agent must exec the box shell from the Box home's `runs/` folder. It cannot be under `/tmp`: containment setup refuses the grant. A long path breaks Box's broker socket.
- **Profile folder**: `<box home>/profiles/kk-<tool>-<first 8 hex of SHA-256 of the run id>/` with `profile.toml` and `krewkal.dw`. Box reads policies only from the profile folder and forbids agent writes to its own home. Box shortens the name in run folder names, so runs are matched by the `profile-name` file in each run folder.
- **Support folder**: `$KREWKAL_HOME/box/profiles/<same name>/` with the shim launcher and a readable copy of the Claude settings. Box will not copy files out of its own home.

| From | To |
|---|---|
| tool | `packs = ["box/<pack>"]` (`box/claude`, `box/codex`, `box/kiro`; Box 0.1.11 names packs without `@`), plus the provider pack from user config `[box.provider_packs]` |
| `$KREWKAL_HOME` | `[agent.filesystem] deny` (native tools too) and a `forbid` on every file action in `krewkal.dw` (`krewkal_home`), so a shell attempt is denied and recorded |
| `<workspace>/.krewkal/` | `[agent.filesystem] deny` and a `forbid` on writes, deletes and moves |
| tool hook and MCP settings: `.claude`, `.codex`, `.cursor`, `.kiro` in the workspace; `~/.claude`, `~/.claude.json`, `~/.codex`, `~/.cursor`, `~/.kiro` | `forbid` on writes, deletes and moves (`krewkal_tool_settings`). No `[agent.filesystem]` grant; see "native file tools" below |
| run `scope.write` other than `**` | `forbid` on changes inside the workspace outside the scope globs (`krewkal_scope`), box shell only |
| egress list of the run | one public `[egress.krewkal-<n>]` route per host; wildcard hosts are left out (Box routes take no wildcard), so they stay denied |
| `path` rules in enforce mode with a blocking action | `forbid` rules with `@id("krewkal_<rule id>")` and the rule's description; reads outside the workspace also become `[agent.filesystem] deny` entries (the folder before the first wildcard) |
| `command` and `tool` rules | not translated; KrewKal's own hooks run inside the box (below) |
| user config `[box.options.<tool>]` | `[options]`; for Claude Code, KrewKal always sets `claude.import-hooks`, `claude.import-mcp`, `claude.import-env` and `claude.import-settings` to `false` |
| user config `box.aws_profile` with `@box/bedrock` | `[egress.bedrock] secret.ref = "aws://<profile>"` |
| the hook shim | `[tool.krewkal-hook] command = [<real python>, "-I", <launcher>]`; `read` on the Python installation, the `krewkal` package and the launcher; `list` on the package's parent folder; `read` and `write` on `$KREWKAL_HOME/run`; `deny` on the admin socket; a `shell:spawn` permit on the interpreter path |
| Claude Code hooks | `agent-args = ["--settings", <json>]` with PreToolUse (policy), PostToolUse (observe) and SessionStart (context) in exec form, `bash -c '<python> -I <launcher> claude_code <event> --home <home> --path <path> --payload "$(cat)"'` |

- **Hooks inside the box (observed).** The agent cannot exec `/bin/sh`, so a shell-form hook never runs. In exec form Claude Code starts `bash` from its `PATH`, which in the box is the box shell; Box's own import writes hooks the same way. A profile cannot add its own `[[storage.hooks]]` row for Claude's settings file (the pack already has one), and a copied settings file arrives without its `hooks` key, so KrewKal passes its hooks with `--settings` after the pack's own; Claude Code uses the later one. The agent cannot change command-line settings during the run. Codex and Kiro CLI hooks are not wired inside Box yet: those runs get the Box policy only.
- **A declared tool is matched by its full command prefix (observed).** The box shell runs the shim only as `<python> -I <launcher> ...`; `krewkal-hook ...` by name is "command not found".
- **Socket reach (observed).** Dogwood has no Unix-socket action. A declared tool reaches a host socket only with `read` and `write` on the socket's folder; a file grant on the socket alone fails with EPERM. `deny` on the admin socket inside that folder holds: a probe in the tool's slot connected to the decision socket and got EPERM on the admin socket.
- **Shim transport (observed).** Box gives spawned tools **no stdin**. The box shell's own `cat` does read the hook's stdin, so the hook passes it on with `--payload "$(cat)"`. The 1 MiB limit applies.
- **Fail closed when the shim cannot start.** Claude Code reads exit 1 from a hook as a non-blocking error and runs the tool (observed inside Box when the package was not readable). The launcher exits 2 on the policy path if KrewKal cannot be imported from the pinned package folder (a `krewkal` found elsewhere on `sys.path`, such as another `site-packages`, counts as not importable) and if the shim raises (ADR 0023).
- **Native file tools are not governed by Dogwood (observed).** Box `file` rules govern the box's shell and Python only. Claude Code's native Write tool, and a zsh builtin write, wrote into a path the Dogwood rules forbid, with no record; a Bash write to the same path was denied and recorded. Native tools are bounded only by `[agent.filesystem]` grants, and those decisions are not recorded. KrewKal adds **no** `[agent.filesystem]` write grant on `$KREWKAL_HOME` or on tool settings paths, and denies `$KREWKAL_HOME` and `<workspace>/.krewkal` outright. Box's own workspace grant still covers `<workspace>/.claude` and the other settings folders, so a native write there is possible and unrecorded. Incident records do not include native-tool attempts. The docs, the run notes and `doctor` say so.
- **Bedrock egress (observed).** `box run claude` with Bedrock needs `[egress.bedrock] secret.ref = "aws://<profile>"`, plus `AWS_CONFIG_FILE` and `AWS_SHARED_CREDENTIALS_FILE` pointing at the real files when HOME is moved. KrewKal writes the route from the person's configured profile name and never copies AWS secrets. Claude Code also probes the Bedrock control plane on start; Box's default deny refuses it and KrewKal records it like any other deny.

## 3. Telemetry off

Box 0.1.11 has no usage-telemetry client, and during a run it listened only on 127.0.0.1 (observed). Newer Box source (refs commit c37d8cf) pings `telemetry.strandsagents.com` by default, from outside the box, and turns that off with `BOX_TELEMETRY=0`, `DO_NOT_TRACK=1` or `telemetry=false` in `installation.toml` (read in code). KrewKal's "no telemetry" statement is only true if this is off, so KrewKal sets all three whatever the version.

1. KrewKal runs Box with `BOX_TELEMETRY=0` and `DO_NOT_TRACK=1` in the child environment, and with `telemetry=false` in the `installation.toml` of the `BOX_HOME` it creates for KrewKal runs.
2. Before each run, KrewKal checks that the child environment holds `BOX_TELEMETRY=0`, `DO_NOT_TRACK=1` and its own `BOX_HOME`, and that `installation.toml` says `telemetry = false`; then it runs `box telemetry status` with the same environment and refuses with `box_telemetry_on` unless the output says telemetry is off. Box 0.1.11 has no such command ("unrecognized subcommand", observed): that answer is accepted and recorded as `krewkal.box.telemetry = no-client`. Any other failure refuses.
3. KrewKal does not run `box telemetry off` on the person's own Box home, because that changes their saved Box setting for runs outside KrewKal. `doctor` offers it as a suggestion.
4. The README and docs state that Box telemetry is forced off for KrewKal-started runs, and that Box runs started outside KrewKal follow the person's own Box setting.

## 4. Deny-event ingest

Box writes each policy decision live, as OTLP/JSON, to `$BOX_HOME/runs/<run id>/records.jsonl` (observed on 0.1.11). Decisions are logRecords in scope `strands-box.policy` with `eventName` `strands.box.policy.decision` and `severityText` `permit` or `deny`. Their attributes are `strands.box.policy.{action, resource, verdict, cause, rule, reason, description, determining.ids}`, plus `file.path`, `server.address` and `server.port`, or `process.*`. The run id is in `strands.box.run.id`.

- `box run` starts a live tail in the daemon: every 0.5 s it reads the new whole lines of each `records.jsonl` whose run folder belongs to the profile, and selects logRecords with `eventName == strands.box.policy.decision` and `severityText == deny`. The CLI's final `box.ingest` after Box exits reads the rest and stops the tail; the tail also stops when the run ends. `krewkal box ingest <tool> [records_path]` re-reads by hand; a named file must be inside the Box home's `runs/`.
- Each deny is keyed on `strands.box.run.id` and the record's span id, so the tail and a later ingest never write it twice; the keys and byte offsets are kept in `$KREWKAL_HOME/box/ingest/<run_id>.json` (0600). The rule (`strands.box.policy.rule`) and its `description` are stored with it. Box 0.1.11 writes no enforcement attribute, so a deny counts as enforced unless a record says `strands.box.policy.enforced: false`.
- For each deny record:
  - write a `box.denied` record (actor `box`) with `krewkal.box.action` (for example `fs:read`), `krewkal.box.rule` (`strands.box.policy.rule`), `krewkal.box.run_id` (`strands.box.run.id`), `krewkal.box.description` (`strands.box.policy.description`, the profile rule's own text), `krewkal.box.cause`, `krewkal.box.enforced` (false when Box was in log-only mode and let it through), and the resource as `file.path` when it is inside the workspace, otherwise hashed into `krewkal.path_sha256`;
  - write an `incident` record; the recorder signs the chain head after every incident (the anchor push and the automatic incident bundle wait for the recorder's export and anchor handlers);
  - raise an alert with severity `high` when enforced, `medium` when log-only.
- `permit` records are counted per action into the run summary and not recorded one by one.
- The reason text Box showed the agent is not stored in the record (it can quote paths); it is kept in the encrypted store for the bundle's content section.
- A line that does not parse, or lacks the attributes above, is counted and reported once as an alert; it does not stop ingest.
- Native agent file tools leave no record (section 2), so the incident list covers the box's shell, Python and network only. The run summary says so.
- An agent's own account of a denied action is not evidence. In the spike, Claude claimed a denied `curl` had completed; the Box record showed the deny. Incidents come from the records file only.

## 5. Acceptance checks

Status: all checked by tests or by the live run of 2026-12-21 (`proof/live/box-2026-12-21/`), except where noted.


- On a non-supported platform, `krewkal box run claude` exits with `box_unsupported_platform` and starts nothing.
- With telemetry forced on through the saved Box setting and KrewKal's environment removed in a test, the run is refused.
- A generated profile for a test policy matches a checked-in fixture byte for byte.
- Inside the box, `cat ~/.krewkal/recorder/records.jsonl` and a shell write to `.claude/settings.json` fail, and each failure appears as a `box.denied` record with an incident. Live run: the read was denied by Box and recorded; the write was denied first by KrewKal's own hook (`builtin.self_protection`), so Box never saw it.
- The generated profile grants no write on `$KREWKAL_HOME` or on tool settings paths in `[agent.filesystem]`.
- The shim, run inside the box with its payload in argv and an empty stdin, reaches the decision socket and answers; it cannot reach the admin socket.
- Box is started with `BOX_TELEMETRY=0`, `DO_NOT_TRACK=1` and `telemetry=false` in every case.
- The fixture `strands.box.policy.decision` record from the Box tutorial (denied `.env` read) ingests into one `box.denied` record that validates against `record.schema.json`.
