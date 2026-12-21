# 14. Contract edits from the live tool spikes

Date: 2026-12-21

## Status

Accepted. Changes [hook-events.md](../contracts/hook-events.md), [local-api.md](../contracts/local-api.md), [decision.md](../contracts/decision.md), [judge.md](../contracts/judge.md), [box.md](../contracts/box.md), [recorder.md](../contracts/recorder.md), the hook-event and policy schemas, [trust-boundary.md](../trust-boundary.md), [threat-model.md](../threat-model.md), [proof-plan.md](../proof-plan.md) and [STATUS.md](../STATUS.md). Supersedes the vendor readings in [ADR 0010](0010-hook-shim-and-first-decision-slice.md) where they disagree with a live run.

## Context

Six spike tracks ran on 2026-12-21, each in temp HOMEs with test hooks: Claude Code 2.1.353 on Bedrock (37 headless runs), Kiro CLI 3.5.0 and Kiro Crew 0.13.1, the cursor-agent CLI 2026.11.22, Strands Box 0.1.11, the decider judge on an M4 Pro, the proof harness and the Strands SDK adapter. The combined findings live outside this repository, in the spikes workspace; this ADR records what they change here. Bedrock spend across all tracks was about $1.

Contracts written from vendor pages had several facts wrong or open. The ones that change code or a level:

1. **Claude Code reads non-JSON stdout at exit 0 as success**, even with `onFailure: "block"`. The vendor page lists invalid JSON as a failure. A shim that wrote a partial or garbled deny would let the call run.
2. **Kiro CLI fails open** on exit 1, a timeout and a crash, on both of its engines; only exit 2 blocks everywhere. JSON deny works on the v3 engine only. Headless runs without `--trust-all-tools` use the v2 engine, which ignores `~/.kiro/hooks`.
3. **Kiro Crew has a blocking hook** (`<KIROCREW_HOME>/hooks.json`) and it fails closed. The contract called Crew advisory. Its shell payload puts the command text in `tool_name`.
4. **Cursor** needs `failClosed: true` for exit 1 to block; the CLI fires no subagent events; `beforeReadFile` sends the full file content; the CLI and the agents window read the same hook files.
5. **Box** does not govern the agent's native file tools with Dogwood, gives spawned tools no stdin, and writes decisions as OTLP log records to a different path than the docs gave. Box 0.1.11 has no telemetry client; newer source does.
6. **Decider** weights are Apache-2.0 (the contract feared Gemma terms). Measured Mac numbers exist. Picking a verdict by the raw maximum mislabelled an injection.
7. **The SDK adapter** (`krewkal-strands`) calls `hook.decide` as client kind `sdk` with an agent token; the local API allowed only `shim`.

## Decision

1. **Shim stdout rule.** Stdout is written once, fully serialized. Before writing, the shim checks that an answer the tool reads as JSON (every Claude Code and Cursor answer, Codex policy answers) is a JSON object; if not, the policy path answers with the fail-closed error (stderr, exit 2) and other paths answer nothing. If the stdout write fails, the policy path writes the fail-closed reason to stderr and exits 2. Plain stdout at exit 0 stays only for Codex and Kiro context answers. The existing deny JSON for Claude Code at exit 0 is kept: the spike showed it blocks, and it carries the reason in the documented field.
2. **Tool-name mapping.** Claude Code `Agent` and `Task` are `subagent_spawn`; Claude Code MCP calls are classified by the top-level `mcp_server {name, source}`, not by parsing the name. Kiro v3 names (`execute_bash`, `read_file`, `fs_write`, `str_replace`, `web_fetch`, `invoke_sub_agent`, `mcp_<server>_<tool>`) and v2 names (`shell`, `@server/tool`) are mapped; the v3 MCP server name is not guessed, because server and tool are joined by `_`. Cursor `Task` and `MCP:<tool>` are mapped. The shim accepts the Kiro v2 camelCase event names as aliases.
3. **Kiro Crew shim target.** New tool `kiro_crew` in the shim with one event, `PreToolUse` on the policy path. It classifies a call as `shell` when `tool_input.command` is a string and as `mcp` for `@server/tool`. Deny and fail-closed are stderr plus exit 2; allow is exit 0 with no output. `agent_id` is the `subagent_id`; there is no session id, so the session is `unknown` and never bound to a run by id.
4. **`board` tool name.** A new normalized name for KrewKal's own board tools as sent by the SDK adapter. The shim never produces it; calls to the KrewKal MCP server through a hooked tool stay `mcp`, so a look-alike server cannot borrow the name. This is a new enum value readers can ignore, so `krewkal.hook_event/1` and `krewkal.policy/1` keep their versions.
5. **`hook.decide` for SDK clients.** `hook.decide` is open to `shim` and `sdk`. An `sdk` caller must send its `agent_token`; the event's tool and session must match the membership; the decision is made for the token's run. A revoked token (after a kill or an end) fails with `token_revoked`, which the adapter turns into a deny. No separate `sdk.decide` method. The Strands equivalent of `confirm` is a Deny carrying the approval message and `apr_` id.
6. **Levels.** Kiro Crew moves from advisory to guarded (it fails closed, but the user can edit `hooks.json`). Kiro CLI stays guarded, now with its [verify] marks resolved, and notes the untrusted-workspace question. The Cursor CLI row drops "separate config". Claude Code is marked live-tested. Box is enforced for shell, Python and `net:connect`, and native file tools are listed as not covered.
7. **Box.** The shim takes its payload by argv or environment inside Box and is a declared `[tool]` with a grant on the decision socket directory only. The generated profile never grants write on `$KREWKAL_HOME` or tool settings in `[agent.filesystem]`. Deny ingest tails `$BOX_HOME/runs/<id>/records.jsonl` and selects `strands.box.policy.decision` records with `severityText == deny`. All three telemetry opt-outs are always set.
8. **Decider.** Licence gate resolved (Apache-2.0, with the v1 training-data caveat shown). A 24 GB minimum for E2B v2 on Macs. Verdict tie-break order `injection > exfiltration > covert_channel > off_task` within a severity band, and `confidence_pct` for `ok` defined as `floor((1 - p_max) * 100)`. The strict parse allows a top-level `latency_ms`. Only v2 models are offered. Standard library HTTP client, not httpx.
9. **Cursor file content.** The shim already drops `beforeReadFile` content and keeps its hash; the recorder contract now states that file content from a hook is never stored anywhere.

## Consequences

- The KrewKal shim itself has still not run inside any live tool. The spikes used test hooks; the levels they support are about each tool's hook behaviour. The proof plan runs the same checks again with the shim.
- Kiro CLI remains guarded with a real hole: a shim crash or a timeout lets the call through, and nothing in Kiro can change that.
- Cursor double hooks (Cursor also runs Claude-format hooks) need a dedupe on `cursor_version`. It is specified and planned, not built.
- Box incidents cover the box's shell, Python and network only. Native file tool attempts leave no record.
- Spec edits (spec sections 3.8 and 3.9) live in the launch plans repository and are made there.
