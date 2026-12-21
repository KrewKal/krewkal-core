# Hook events

Contract: `krewkal.hook_event/1`. Schema: [`hook-event.schema.json`](hook-event.schema.json). Owner: connectors. Status: built for Claude Code, Codex, Cursor and Kiro CLI; not yet checked against live tools.

Each tool calls `krewkal hook <tool> <event>` (the hook shim) with its own JSON on stdin. The shim maps it to one normalized event, asks the daemon over the local socket ([local-api.md](local-api.md) `hook.decide` or `hook.context`), and writes the answer back in the tool's own format.

Vendor facts below were read from the official pages on 2026-12-21. Anything marked **[verify]** is not confirmed by an official page and must pass the live tool matrix (spec section 5.4) before any external copy relies on it. Vendor docs move often; connectors pin a minimum tool version and `krewkal doctor` re-checks it.

| Tool | Official hooks page |
|---|---|
| Claude Code | https://code.claude.com/docs/en/hooks |
| Codex CLI | https://learn.chatgpt.com/docs/hooks |
| Cursor (agents window) | https://docs.grok.com/build/agents-window/hooks |
| Kiro CLI | https://kiro.dev/docs/hooks/ and https://kiro.dev/docs/hooks/types/ |

## 1. Shim command line

```text
krewkal hook <tool> <raw-event> --home <abs path> [--path context|policy|observe]
```

- `<tool>` is one of `claude_code`, `codex`, `cursor`, `kiro_cli`. `--path` is set by `krewkal connect` from the table in section 3 and never guessed by the shim.
- The shim is stdlib-only Python. It reads at most 1 MiB from stdin, checks kill files ([run.md](run.md) section 4), connects to the socket, and answers.
- The shim never prints anything to stdout except the tool's answer format. Diagnostics go to `$KREWKAL_HOME/logs/shim.log` (0600), not stderr, except where stderr is the tool's deny channel.

## 2. Normalized event

### 2.1 Fields

| Field | Source |
|---|---|
| `event` | section 3 tables |
| `path` | `--path` |
| `tool`, `tool_version` | `<tool>`; version cached by `connect` |
| `session_id` | Claude Code, Codex, Kiro `session_id`; Cursor `conversation_id` |
| `agent_id` | the tool's subagent id where given (section 3.5); `main` where the tool states the event came from the top-level agent; otherwise `unknown` |
| `agent_type`, `parent_agent_id` | where given |
| `cwd` | `cwd`; Cursor: `cwd` if present, else the first of `workspace_roots` |
| `tool_name`, `tool_name_raw`, `tool_input`, `tool_use_id`, `mcp_server` | section 2.2 |
| `permission_mode` | Claude Code `permission_mode`; others absent |
| `model` | Codex `model`; Cursor `subagent_model` on `subagentStart`; others absent |
| `raw_sha256`, `truncated` | computed by the shim |

String values in `tool_input` longer than 8 KiB are cut to 8 KiB and `truncated` is set. Rules see the cut value; the `raw_sha256` covers the full payload.

### 2.2 Normalized tool names

| Normalized | Claude Code | Codex | Cursor | Kiro CLI |
|---|---|---|---|---|
| `shell` | `Bash`, `PowerShell` | `Bash` (`tool_input.command`) | `beforeShellExecution` (`command`), or `preToolUse` with the shell tool **[verify name]** | shell tool name **[verify]** |
| `file_read` | `Read`, `Glob`, `Grep` | **[verify]** | `beforeReadFile` (`file_path`) | **[verify]** |
| `file_write`, `file_edit` | `Write`, `Edit` | `apply_patch` (`tool_input.command`), as `file_edit` | `preToolUse` write and edit tools **[verify names]** | **[verify]** |
| `mcp` | `mcp__<server>__<tool>` | `mcp__<server>__<tool>` | `beforeMCPExecution` (`tool_name`, `tool_input`, `mcp_server_name`) | **[verify]** |
| `web_fetch` | `WebFetch` | not hookable (hosted) | **[verify]** | **[verify]** |
| `web_search` | `WebSearch` | not hookable (hosted `WebSearch`) | **[verify]** | **[verify]** |
| `subagent_spawn` | `Agent` | none at PreToolUse; `SubagentStart` observed | `subagentStart` | none documented |
| `send_message` | `SendMessage` **[verify that PreToolUse fires on it]** | none | none | none |
| `other` | anything else | anything else | anything else | anything else |

For `mcp`, the shim splits `mcp__<server>__<tool>` into `mcp_server` and the tool. Claude Code's docs advise basing trust on its `mcp_server.source` value rather than the name prefix; the shim copies that value into `tool_input` under `_krewkal_mcp_source` when present **[verify field shape]**.

Unrecognised tool names map to `other`. Policy rules on `other` can still match by `tool_name_raw` through a `tool` rule on `other`.

## 3. Event mapping per tool

Paths: **context** hooks fail open; **policy** hooks fail closed where the tool supports it; **observe** hooks never block. Context and policy are separate code paths in the shim and the daemon. The context path is today's fail-open memory hook behaviour and stays fail-open; nobody "fixes" it into fail-closed (spec section 3.3).

### 3.1 Claude Code

| Raw event | Normalized | Path | Blocks | Notes |
|---|---|---|---|---|
| `SessionStart` | `session_start` | context | no | answer `hookSpecificOutput.additionalContext` (capped by Claude Code at 10,000 characters) |
| `SubagentStart` | `subagent_start` | context | no ("context only" per docs) | spawn caps use `PreToolUse` on `Agent` instead |
| `PreToolUse` | `pre_tool` | policy | yes | all tools, matcher `*`; `onFailure: "block"` (v2.1.295+) |
| `PermissionRequest` | `permission_request` | policy | yes | **[verify fields]** |
| `PostToolUse` | `post_tool` | observe | no | counts and records |
| `TaskCreated`, `TaskCompleted`, `TeammateIdle` | `task_created`, `task_completed`, `teammate_idle` | observe | exit 2 can block; P0 observes only | `onFailure` has no effect on `TaskCompleted`, `TeammateIdle`, `Stop`, `SubagentStop` |
| `SubagentStop`, `Stop` | `subagent_stop`, `stop` | observe | | |

Common input: `session_id`, `transcript_path`, `cwd`, `permission_mode`, `hook_event_name`, plus `prompt_id`, `scratchpad_dir`, `effort` in recent versions. `PreToolUse` adds `tool_name`, `tool_input`, `tool_use_id`. Inside a subagent or in-process teammate, hooks carry `agent_id` and `agent_type`. With no `agent_id`, the event is from the main session and the shim sets `agent_id: main`.

Timeouts: Claude Code's default command-hook timeout is 600 s, and a timed-out `PreToolUse` hook does not block unless `onFailure` is `block`. KrewKal sets `onFailure: "block"` and `timeout: 10` on its policy hooks.

### 3.2 Codex CLI

| Raw event | Normalized | Path | Notes |
|---|---|---|---|
| `SessionStart` | `session_start` | context | |
| `SubagentStart`, `SubagentStop` | `subagent_start`, `subagent_stop` | observe | carry `agent_id` |
| `PreToolUse` | `pre_tool` | policy | `Bash`, `apply_patch`, local MCP tools only; hosted tools such as `WebSearch` are not covered |
| `PermissionRequest` | `permission_request` | policy | |
| `PostToolUse` | `post_tool` | observe | |
| `UserPromptSubmit`, `Stop`, `SessionEnd` | `user_prompt`, `stop`, `session_end` | observe | |

Common input: `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `model`. `PreToolUse` adds `turn_id`, `tool_name`, `tool_use_id`, `tool_input`. **`agent_id` is not on `PreToolUse`**, so per-agent caps and attribution for Codex tool calls are advisory; subagents share the parent `session_id`.

Failure behaviour: MCP hook errors do not block. The failure behaviour of command hooks is not defined on the page **[verify]**; output with unsupported fields counts as a failed hook run and the call continues. New or changed non-managed hooks are skipped until the user trusts their hash, so `krewkal doctor` checks trust state after every `connect`.

### 3.3 Cursor (agents window)

| Raw event | Normalized | Path | Notes |
|---|---|---|---|
| `beforeShellExecution` | `pre_tool` (`shell`) | policy | input `command`, `cwd`, `sandbox` |
| `beforeMCPExecution` | `pre_tool` (`mcp`) | policy | input `tool_name`, `tool_input`, `mcp_server_name`, and `url` or `command` |
| `beforeReadFile` | `pre_tool` (`file_read`) | policy | input `file_path`, `content`, `attachments`; the shim drops `content` before sending, keeping its hash |
| `preToolUse` | `pre_tool` | policy | input `tool_name`, `tool_input`, `tool_use_id`, `cwd`; `ask` is not enforced here |
| `subagentStart` | `subagent_start` | policy | input `subagent_id`, `subagent_type`, `task`, `parent_conversation_id`, `tool_call_id`, `subagent_model`, `is_parallel_worker`; used for `max_subagent_spawns`; `ask` is treated as deny |
| `postToolUse`, `stop` | `post_tool`, `stop` | observe | |

Common input: `conversation_id`, `generation_id`, `hook_event_name`, `workspace_roots`. Tool hooks inside a subagent carry no per-subagent id **[verify]**, so `agent_id` is `unknown` for them.

Failure behaviour: `failClosed` defaults to `false`; KrewKal writes `failClosed: true` on every policy hook. Permission hooks block on invalid JSON even without it. Dashboard-managed hooks do not take `failClosed`.

Config: project `.cursor/hooks.json`, user `~/.cursor/hooks.json`, enterprise `/Library/Application Support/Cursor/hooks.json` (macOS) or `/etc/cursor/hooks.json` (Linux). The terminal and CLI use different paths, event names and defaults and are P1.

### 3.4 Kiro CLI (V3)

| Raw event | Normalized | Path | Notes |
|---|---|---|---|
| `SessionStart` (also `AgentSpawn`) | `session_start` | context | matcher `session_type`: `main`, `subagent`, `workflow_step` |
| `PreToolUse` | `pre_tool` | policy | how it blocks is not documented on the page **[verify exit 2 and stderr]** |
| `PermissionRequest` | `permission_request` | policy | exit 2 denies (documented) |
| `PostToolUse` | `post_tool` | observe | |
| `SubagentStop` | `subagent_stop` | observe | carries `agent_id`, `agent_name` |
| `SessionEnd` | `session_end` | observe | |

Input fields seen in the page's examples: `hook_event_name`, `cwd`, `session_id`, `tool_name`, `tool_input`. Tool events carry no agent id, so `agent_id` is `unknown`. Hooks are stored in `.kiro/hooks/*.json`; the current KrewKal connector writes an older format and must migrate. No managed lock is documented. Default timeout is not stated **[verify]**.

### 3.5 Kiro Crew

Kiro Crew is reached through the KrewKal Crew App (MCP) and the provider path, not through hooks. It is **advisory** in the enforcement table: posts and inbox work, and no tool call is blocked. Whether Crew exposes a blocking hook is **[verify]**.

### 3.6 Identity summary

| Tool | `agent_id` on policy events | Per-agent caps |
|---|---|---|
| Claude Code | yes, inside subagents and teammates | enforced as reported |
| Codex | no | advisory |
| Cursor | no on tool hooks **[verify]**; yes on `subagentStart` | advisory, spawn cap enforced |
| Kiro CLI | no | advisory |

## 4. Failure handling

| Path | Daemon unreachable, timeout, error, or invalid answer | Shim output |
|---|---|---|
| context | proceed | nothing on stdout, exit 0 |
| policy | deny | the tool's deny format (section 5) with reason "KrewKal could not check this call, so it is blocked. Run `krewkal doctor`." and exit 2 |
| observe | ignore | nothing, exit 0 |

A kill file found by the shim denies every policy event and returns no context on context events, without asking the daemon.

## 5. Answer formats

| Outcome | Claude Code `PreToolUse` | Codex `PreToolUse` | Cursor permission hooks | Kiro CLI `PreToolUse` |
|---|---|---|---|---|
| proceed | exit 0, no output (normal permission flow applies) | exit 0, no output | `{"permission": "allow"}` | exit 0, no output |
| deny, guide, confirm | `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "<reason and feedback>"}}`, exit 0 | same JSON as Claude Code (the documented preferred form) | `{"permission": "deny", "agent_message": "<reason and feedback>", "user_message": "<short reason>"}` | reason on stderr, exit 2 **[verify]** |
| fail-closed error | reason on stderr, exit 2 | reason on stderr, exit 2 | `{"permission": "deny", ...}` and exit 2 | reason on stderr, exit 2 |

- KrewKal never answers `allow` to Claude Code or Codex, so it never skips the tool's own permission prompt. Proceed means "no objection".
- `ask` and `defer` are not used at P0 ([decision.md](decision.md) section 6).
- Context answers: Claude Code `hookSpecificOutput.additionalContext`; Codex and Kiro plain stdout **[verify]**; Cursor has no session context hook in this contract.

## 6. Acceptance checks

- A captured payload for each (tool, raw event) in section 3, stored under `tests/fixtures/hooks/`, normalizes to an event that validates against `hook-event.schema.json`.
- For each tool, a deny decision renders to the exact format in section 5.
- With the socket missing, every policy fixture produces the tool's deny format and every context fixture produces empty output and exit 0.
- No path in the shim reads `KREWKAL_HOME` from the environment when `--home` is given.
