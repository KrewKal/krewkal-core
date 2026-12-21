# 15. Tool connectors, one-step install and uninstall

Date: 2026-12-21

## Status

Accepted. Builds `krewkal connect`, `disconnect`, `uninstall`, the connect step of `init`, the tool section of `doctor` and `doctor --fix`, and the daemon methods `connector.connect`, `connector.disconnect`, `uninstall` and `doctor.fix`. Changes [cli.md](../contracts/cli.md), [local-api.md](../contracts/local-api.md), [hook-events.md](../contracts/hook-events.md), [trust-boundary.md](../trust-boundary.md), [proof-plan.md](../proof-plan.md) and [STATUS.md](../STATUS.md).

## Context

The hook shim existed but no command wrote it into any tool, so a person had to edit five tools' settings by hand. [ADR 0014](0014-contract-edits-from-live-spikes.md) recorded what each tool needs, from live spike runs with test hooks. The KrewKal shim itself had not run inside any live tool.

Two constraints shape the design. The CLI must never write tool settings itself (local-api.md section 3): changes go through the daemon after a presence check. And the person should be asked once, not once per tool, before KrewKal edits other tools' files.

## Decision

1. **One presence check per call, many tools per call.** `connector.connect`, `connector.disconnect` and `doctor.fix` take a list of tools. `krewkal init` detects the installed tools and connects them all in one call, so a new install asks for presence twice in total (the starter policy and the connect step). `--no-connect` and `--tools` change that. `--dry-run` needs no presence and changes nothing.
2. **The CLI finds binaries; the daemon checks them.** A launchd or systemd daemon has a minimal PATH, so the CLI passes the absolute paths of `claude`, `kiro-cli`, `kirocrew`, `cursor-agent`, `codex` and `git` from the person's PATH. The daemon accepts only those names, as existing executable files, and shows them in the presence facts. `KIROCREW_HOME` is passed the same way.
3. **Claude Code: a plugin from a content-pinned source.** A `directory` marketplace runs hooks from its source directory, which an agent can edit. The connector renders the plugin into `$KREWKAL_HOME/connectors/claude_code/plugin`, commits it to a local git repository, and writes a local marketplace whose entry is a `url` source (`file://`) pinned to the commit's full SHA. Claude Code clones that commit into its plugin cache and runs it from there. A live run replaced the source `hooks.json` with an empty one after install, and the deny still held. The plugin carries PreToolUse with `onFailure: "block"` and a 10 s timeout, observe hooks (PostToolUse, SubagentStop, Stop), context hooks (SessionStart, SubagentStart) and a `krewkal` skill. User scope only.
4. **Kiro CLI: both engines.** `~/.kiro/hooks/krewkal.json` for the v3 engine and a `krewkal` agent in the universal format, set as `chat.defaultAgent`, for the v2 engine. The previous default agent is stored and restored on disconnect. Kiro rewrites the agent file in place and keeps a `.bak` copy (observed on 3.13.0); disconnect removes that copy too.
5. **Kiro Crew:** one entry with id `krewkal-pretool` in `<KIROCREW_HOME>/hooks.json`; other entries, counters and keys are kept.
6. **Cursor:** `preToolUse` and `beforeReadFile` with `failClosed: true`, `postToolUse` to observe, in `~/.cursor/hooks.json` or the workspace file. No `beforeShellExecution` or `beforeMCPExecution`, because `preToolUse` already sees Shell and `MCP:<tool>` calls and a second policy hook would decide each call twice.
7. **Codex:** `~/.codex/hooks.json` (or `$CODEX_HOME`), configuration only, labelled not live-tested everywhere it appears.
8. **MCP server entries only when the server exists.** The stdio MCP server is planned. Connectors write MCP entries only when `krewkal.mcp.server` is importable, so a tool never shows a failed server. Re-running `connect` or `doctor --fix` adds them later.
9. **Ownership.** An entry is KrewKal's when its command runs `-m krewkal hook` (or by its fixed id or file name). Connect replaces only KrewKal's entries; a file that is not valid JSON is never overwritten; the first change to a file KrewKal did not create is backed up to `$KREWKAL_HOME/connectors/backups/` (0600). State lives in `$KREWKAL_HOME/connectors/state.json`. Each connect, disconnect and repair writes a `tool.connected` record.
10. **Uninstall.** The daemon checks presence, disconnects every tool and stops itself. The CLI then removes the user service and, unless `--keep-data`, copies the recorder chain to `~/krewkal-record-<time>` (skipped with `--purge`) and deletes `$KREWKAL_HOME`. Workspace policy files, OS keychain items and the package itself are left, and the output says so.
11. **Doctor.** Per tool: connected, level, live-tested, and findings: Claude Code version, plugin enabled, installed commit equals the pin, PreToolUse with `onFailure: "block"`, `disableAllHooks` in user or workspace settings (level drops to advisory), KrewKal hooks also in `settings.json` or a second KrewKal plugin (double registration), no managed settings (mods can override a hook block). Kiro: v3 file, v2 agent, default agent, fail-open note, untrusted workspace [verify]. Kiro Crew: entry present and enabled. Cursor: `failClosed` on every policy hook, Claude-format double registration. Codex: hook present, trust reminder, not live-tested. `doctor --fix` re-runs connect for the connected tools; it never clears `disableAllHooks`, which lives in files KrewKal does not own.

## Live results

`proof/live/connectors_live.py` ran on 2026-12-21 with Claude Code 2.1.353 (Bedrock, Haiku 4.5), Kiro CLI 3.13.0 (v3 and v2 engines), Kiro Crew 0.13.1 (gateway path) and cursor-agent 2026.11.22, in one temporary HOME. For every tool: `init` connected it, an allowed shell call ran, a call the policy denies did not run, and after `krewkal run kill` the next call did not run. `uninstall --keep-data` left no KrewKal entry in any tool file. Evidence: `proof/live/2026-12-21-connectors/evidence.json`. Bedrock spend for the final run was $0.046.

## Consequences

- Kiro v3 runs both the global hook file and the default agent's hooks, so with the `krewkal` agent as default each v3 call is decided twice (observed: two identical decisions per call). Safety is the same; tool-call counters and caps count those calls twice. A daemon dedupe on `tool_use_id` is the fix and is not built.
- Cursor reads are decided at `preToolUse` and at `beforeReadFile`, so file reads also count twice.
- The plugin cache is still a user-writable directory. The pin stops edits to the source from taking effect, and `doctor` checks the installed commit, but an agent with shell access can edit the cache. The level stays guarded.
- The connectors embed absolute paths (the interpreter and `$KREWKAL_HOME`), so moving the virtual environment needs `krewkal doctor --fix`.
- The live runs used the presence test mode. No person answered a real OS prompt for `connect`.
