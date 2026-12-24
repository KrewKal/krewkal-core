# Hook events

Contract: `krewkal.hook_event/1`. Schema: [`hook-event.schema.json`](hook-event.schema.json). Owner: connectors. Status: built for Claude Code, Codex, Cursor, Kiro CLI and Kiro Crew. The vendor behaviour below was checked in live spike runs on 2026-12-21 for Claude Code 2.1.353, Kiro CLI 3.5.0, Kiro Crew 0.13.1 and the cursor-agent CLI 2026.11.22 ([ADR 0014](../adr/0014-contract-edits-from-live-spikes.md)). Those runs used test hooks. On the same day `krewkal connect` wrote the KrewKal shim into Claude Code, Kiro CLI (v2 and v3), Kiro Crew and the Cursor CLI, and a policy deny and a kill each blocked a real tool call in each of them (`proof/live/`, [ADR 0017](../adr/0017-connectors-and-install.md)).

Each tool calls `krewkal hook <tool> <event>` (the hook shim) with its own JSON on stdin. The shim maps it to one normalized event, asks the daemon over the local socket ([local-api.md](local-api.md) `hook.decide` or `hook.context`), and writes the answer back in the tool's own format.

Vendor facts below were read from the official pages on 2026-12-21 and then checked live where a spike covered them. "Observed" marks a fact seen in a live run; where an observation and a vendor page disagree, the observation wins. Anything marked **[verify]** is confirmed by neither and must pass the live tool matrix (spec section 5.4) before any external copy relies on it. Vendor behaviour moves often; connectors pin a minimum tool version and `krewkal doctor` re-checks it.

| Tool | Official hooks page |
|---|---|
| Claude Code | https://code.claude.com/docs/en/hooks |
| Codex CLI | https://learn.chatgpt.com/docs/hooks |
| Cursor (agents window) | https://docs.grok.com/build/agents-window/hooks |
| Kiro CLI | https://kiro.dev/docs/hooks/ and https://kiro.dev/docs/hooks/types/ |
| Kiro Crew | no public hooks page; behaviour from the 0.13.1 spike run |

## 1. Shim command line

```text
krewkal hook <tool> <raw-event> --home <abs path> [--path context|policy|observe] [--payload <json> | --payload-env <NAME>]
```

- `<tool>` is one of `claude_code`, `codex`, `cursor`, `kiro_cli`, `kiro_crew`. `--path` is set by `krewkal connect` from the table in section 3 and never guessed by the shim.
- The shim is stdlib-only Python. It reads at most 1 MiB from stdin, checks kill files ([run.md](run.md) section 4), connects to the socket, and answers.
- The shim never prints anything to stdout except the tool's answer format. Diagnostics go to `$KREWKAL_HOME/logs/shim.log` (0600), not stderr, except where stderr is the tool's deny channel.
- **Stdout rule (every tool).** Stdout is written once, after the answer is fully serialized, and never in part. Claude Code reads stdout that is not valid JSON at exit 0 as plain-text success and runs the tool, even with `onFailure: "block"` (observed on 2.1.353). So an answer the tool reads as JSON is checked to be a JSON object before it is written; if it is not, or if the write fails, the policy path answers with the fail-closed error instead: reason on stderr, exit 2. Plain stdout at exit 0 is used only for Codex and Kiro context answers.
- **Inside Strands Box** spawned tools get no stdin (observed on Box 0.1.11), so the shim takes its payload from argv (`--payload`) or a named environment variable (`--payload-env`, an upper-case name) there ([box.md](box.md) section 2). With either option stdin is not read; the 1 MiB limit still applies, and an unset variable is an empty payload, which fails closed on the policy path. Connectors outside Box keep stdin: a payload near 1 MiB in argv can fail to start the process, which Claude Code reads as a non-blocking error.

## 2. Normalized event

### 2.1 Fields

| Field | Source |
|---|---|
| `event` | section 3 tables |
| `path` | `--path` |
| `tool`, `tool_version` | `<tool>`; version cached by `connect` |
| `session_id` | Claude Code, Codex, Kiro CLI `session_id`; Cursor `conversation_id`; Kiro Crew sends none, so `unknown` |
| `agent_id` | the tool's subagent id where given (section 3.6); `main` where the tool states the event came from the top-level agent; otherwise `unknown` |
| `agent_type`, `parent_agent_id` | where given |
| `cwd` | `cwd`; Cursor: `cwd` if present, else the first of `workspace_roots` |
| `tool_name`, `tool_name_raw`, `tool_input`, `tool_use_id`, `mcp_server` | section 2.2 |
| `permission_mode` | Claude Code `permission_mode`; others absent |
| `model` | Codex `model`; Cursor `subagent_model` on `subagentStart`; others absent |
| `raw_sha256`, `truncated` | computed by the shim |

String values in `tool_input` longer than 8 KiB are cut to 8 KiB and `truncated` is set. Rules see the cut value; the `raw_sha256` covers the full payload.

### 2.2 Normalized tool names

| Normalized | Claude Code | Codex | Cursor | Kiro CLI (v3 / v2) | Kiro Crew |
|---|---|---|---|---|---|
| `shell` | `Bash`, `PowerShell` | `Bash` (`tool_input.command`) | `beforeShellExecution` (`command`), or `preToolUse` with `Shell` (observed) | `execute_bash` / `shell` (observed) | any call whose `tool_input.command` is a string; `tool_name` is the command text itself (observed) |
| `file_read` | `Read`, `Glob`, `Grep` | **[verify]** | `beforeReadFile` (`file_path`), or `preToolUse` with `Read` (observed) | `read_file` (observed) | Kiro names as for Kiro CLI **[verify]** |
| `file_write`, `file_edit` | `Write`, `Edit` | `apply_patch` (`tool_input.command`), as `file_edit` | `preToolUse` with `Write`, which covers both creating and editing a file (observed); `Edit`, `StrReplace` **[verify]** | `fs_write` as `file_write`, `str_replace` as `file_edit` (observed) | as Kiro CLI **[verify]** |
| `mcp` | classified by the top-level `mcp_server {name, source}` field (observed); `mcp__<server>__<tool>` only when that field is absent | `mcp__<server>__<tool>` | `beforeMCPExecution` (`tool_name`, `tool_input`, `mcp_server_name`), or `preToolUse` with `MCP:<tool>` (observed) | `mcp_<server>_<tool>` (v3, observed, preceded by a `tool_load` call) / `@server/tool` (v2, observed) | `@server/tool` (observed) |
| `web_fetch` | `WebFetch` | not hookable (hosted) | **[verify]** | `web_fetch` (observed) | **[verify]** |
| `web_search` | `WebSearch` | not hookable (hosted `WebSearch`) | **[verify]** | **[verify]** | **[verify]** |
| `subagent_spawn` | `Agent` and `Task` (observed: the hook sees `Agent`, while `permission_denials` in the result names `Task`) | none at PreToolUse; `SubagentStart` observed | `Task` at `preToolUse` (observed); `subagentStart` never fired in the CLI | `invoke_sub_agent` (v3, observed) | none seen |
| `send_message` | `SendMessage` (observed: PreToolUse fires on it from the lead and from subagents, and a deny blocks it) | none | none | none | none |
| `board` | not sent by the shim | not sent by the shim | not sent by the shim | not sent by the shim | not sent by the shim |
| `other` | anything else | anything else | anything else | anything else (for example v3 `tool_load`) | anything else |

- **`mcp`.** For Claude Code, the shim sets `mcp_server` from `mcp_server.name` (for example `plugin:krewkal:krewkal`) and copies `mcp_server.source` into `tool_input` under `_krewkal_mcp_source`. Claude Code advises basing trust on the source value rather than the name. For Codex the shim splits `mcp__<server>__<tool>`. For Kiro v3 `mcp_<server>_<tool>` the server and tool are joined by `_`, so the server name cannot be split reliably and `mcp_server` is left out. For Cursor `MCP:<tool>` the server comes only from `beforeMCPExecution`.
- **`board`** is the name the SDK adapter (`krewkal-strands`) sends for KrewKal's own board tools (`post`, `inbox`), so a policy can treat them apart from other tools. Calls to KrewKal's MCP server through a hooked tool stay `mcp` with the server name the tool reports, so a look-alike server cannot borrow the `board` name.
- Unrecognised tool names map to `other`. Policy rules on `other` can still match by `tool_name_raw` through a `tool` rule on `other`.

## 3. Event mapping per tool

Paths: **context** hooks fail open; **policy** hooks fail closed where the tool supports it, in a governed workspace (outside one, see section 4); **observe** hooks never block. Context and policy are separate code paths in the shim and the daemon. The context path is today's fail-open memory hook behaviour and stays fail-open; nobody "fixes" it into fail-closed (spec section 3.3).

### 3.1 Claude Code

| Raw event | Normalized | Path | Blocks | Notes |
|---|---|---|---|---|
| `SessionStart` | `session_start` | context | no | answer `hookSpecificOutput.additionalContext` (capped by Claude Code at 10,000 characters); carries approved lessons (section 5) |
| `SubagentStart` | `subagent_start` | context | no ("context only" per docs) | spawn caps use `PreToolUse` on `Agent` instead; carries approved lessons (section 5) |
| `PreToolUse` | `pre_tool` | policy | yes | all tools, matcher `*`; `onFailure: "block"` (v2.1.295+) |
| `PermissionRequest` | `permission_request` | policy | yes | fields observed on 2.1.353: `session_id, transcript_path, cwd, prompt_id, permission_mode, model, context_window, hook_event_name, tool_name, tool_input, permission_suggestions`. There is no `tool_use_id` |
| `PostToolUse` | `post_tool` | observe | no | counts and records; the shim then asks `hook.context` and answers `hookSpecificOutput.additionalContext` with new board posts when a digest is due (section 5, [ADR 0029](../adr/0029-push-board-posts-into-context.md)). That second call fails open. Whether Claude Code shows PostToolUse `additionalContext` to the model is from the vendor page **[verify]** |
| `UserPromptSubmit` | `user_prompt` | observe | no | the payload's `prompt` (first 2,000 characters) goes to the daemon as the event's `prompt`, so the first prompt of an automatic run gives its one-line task ([ADR 0030](../adr/0030-automatic-runs.md)); never recorded. Field name from Claude Code's documentation [verify] |
| `TaskCreated`, `TaskCompleted`, `TeammateIdle` | `task_created`, `task_completed`, `teammate_idle` | observe | exit 2 can block; P0 observes only | `onFailure` has no effect on `TaskCompleted`, `TeammateIdle`, `Stop`, `SubagentStop` |
| `SubagentStop`, `Stop` | `subagent_stop`, `stop` | observe | | |

Common input: `session_id`, `transcript_path`, `cwd`, `permission_mode`, `hook_event_name`, plus `prompt_id`, `scratchpad_dir`, `effort` in recent versions. `PreToolUse` adds `tool_name`, `tool_input`, `tool_use_id`, and on 2.1.353 also `prompt_id`, `model` and `context_window` (observed). `SessionStart` and `SessionEnd` carry no `permission_mode` (observed). MCP calls carry a top-level `mcp_server: {name, source}` (observed, section 2.2). Inside a subagent or in-process teammate, hooks carry `agent_id` and `agent_type` (observed), plus the parent's `session_id`. With no `agent_id`, the event is from the main session and the shim sets `agent_id: main`. The `PreToolUse` on the `Agent` spawn itself has no `agent_id` (observed). `SendMessage` `tool_input` has the fields `{to, summary, message, type, recipient, recipient_kind, content}`; the lead is addressed as `main` (observed).

Timeouts and failures, observed on 2.1.353: with `onFailure: "block"`, a missing command (exit 127), a crash (exit 1) and a timeout all block, and the timed-out hook process is killed. Without it, all three fail open. **Stdout that is not valid JSON at exit 0 is plain-text success and the tool runs, even with `onFailure: "block"`** (section 1, stdout rule). Claude Code's default command-hook timeout is 600 s; KrewKal sets `onFailure: "block"` and `timeout: 10` on its policy hooks. A trivial Python hook took 30 ms median in session (n=20); Pre plus Post adds about 60 ms per tool call.

Plugin path: a `directory` marketplace runs the plugin's hooks and MCP server from the source directory, not the installed cache (observed), so that directory is a tamper surface. `krewkal connect claude` therefore commits the plugin to a local git repository and lists it in a local marketplace as a `url` source (`file://`) pinned to the full commit SHA; Claude Code clones that commit into its plugin cache and runs it from there (observed on 2.1.353: the deny held after the source `hooks.json` was emptied). The plugin has `PreToolUse` (policy), `PostToolUse`, `UserPromptSubmit`, `SubagentStop` and `Stop` (observe), `SessionStart` and `SubagentStart` (context), and a `krewkal` skill ([ADR 0017](../adr/0017-connectors-and-install.md)).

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

### 3.3 Cursor (agents window and CLI)

| Raw event | Normalized | Path | Notes |
|---|---|---|---|
| `beforeShellExecution` | `pre_tool` (`shell`) | policy | input `command`, `cwd`, `sandbox` |
| `beforeMCPExecution` | `pre_tool` (`mcp`) | policy | input `tool_name`, `tool_input`, `mcp_server_name`, and `url` or `command` |
| `beforeReadFile` | `pre_tool` (`file_read`) | policy | input `file_path`, `content`, `attachments`. Cursor sends the **full file content** even when the hook then denies the read (observed). The shim drops `content` before sending and keeps only its SHA-256 in `tool_input._krewkal_content_sha256`; the daemon and recorder never store it ([recorder.md](recorder.md) section 2) |
| `preToolUse` | `pre_tool` | policy | input `tool_name`, `tool_input`, `tool_use_id`, `cwd`; `ask` is not enforced here |
| `subagentStart` | `subagent_start` | policy | input `subagent_id`, `subagent_type`, `task`, `parent_conversation_id`, `tool_call_id`, `subagent_model`, `is_parallel_worker`; used for `max_subagent_spawns`; `ask` is treated as deny. **Never fired in the CLI** (observed); agents window unverified, so the spawn cap also counts `preToolUse` on `Task` |
| `postToolUse`, `stop` | `post_tool`, `stop` | observe | |

Common input: `conversation_id`, `generation_id`, `session_id`, `model`, `cursor_version`, `hook_event_name`, `workspace_roots` (observed in the CLI).

Subagents (observed in the CLI): a subagent's hooks arrive under a new `conversation_id` with no parent field. The only link is the parent's `postToolUse` for `Task`, whose `tool_output.agentId` equals the child's `conversation_id`, and it exists only after the child finishes. The daemon therefore treats an unlinked `conversation_id` in a workspace with a live run as a child of that run until the link arrives, and `agent_id` is `unknown` for its tool hooks.

Connector (built): `preToolUse` and `beforeReadFile` with `failClosed: true` and a 10 s timeout, `postToolUse` to observe. `beforeShellExecution` and `beforeMCPExecution` are not used, because `preToolUse` already sees `Shell` and `MCP:<tool>` and a second policy hook would decide each call twice; reads are still decided at both `preToolUse` and `beforeReadFile`.

Failure behaviour (observed in the CLI): a JSON `{"permission": "deny"}`, exit 2, and exit 1 **with** `failClosed: true` all block. Exit 1 **without** `failClosed` fails open. KrewKal writes `failClosed: true` on every policy hook. A `preToolUse` deny on `Write` blocks both creating and editing a file; `beforeReadFile` and `beforeMCPExecution` denies work. A file-path rule on `Write` does not stop a shell write to the same path, so path rules also need the shell. Dashboard-managed hooks do not take `failClosed`.

Events (observed in the CLI): workspaceOpen, sessionStart, sessionEnd, afterAgentThought, preToolUse, postToolUse, postToolUseFailure, beforeShellExecution, afterShellExecution, beforeReadFile, afterFileEdit, beforeMCPExecution and afterMCPExecution fire in `-p` mode. beforeSubmitPrompt, afterAgentResponse and stop fire only in the interactive TUI. subagentStart, subagentStop and preCompact never fired.

Config: project `<ws>/.cursor/hooks.json` (loaded only in a trusted workspace), user `~/.cursor/hooks.json` (from the home directory; `CURSOR_CONFIG_DIR` does not move it), enterprise `/Library/Application Support/Cursor/hooks.json` (macOS, read in code only) or `/etc/cursor/hooks.json` (Linux). The CLI reads the same files and event names as the agents window (CLI observed, agents window read in code only). MCP calls appear in `preToolUse` as `MCP:<tool>`, and project MCP servers need approval (`--approve-mcps` or `mcp enable`).

**Claude-format hooks.** Cursor also runs Claude-format hooks from `~/.claude/settings.json` and `<ws>/.claude/settings(.local).json` (observed). When both the Claude Code and the Cursor connector are installed, one Cursor tool call can reach the shim twice. Every Cursor payload carries `cursor_version`, so a `claude_code` shim call whose payload has `cursor_version` is a Cursor call: the shim must count and record it once, under the Cursor connector, while still answering deny where policy denies. This dedupe is **planned** in the shim and in `connect`.

### 3.4 Kiro CLI

Kiro CLI 3.5.0 has two engines (observed):

| How Kiro runs | Engine | Hooks it loads |
|---|---|---|
| Interactive | v3 (KAS) | global `~/.kiro/hooks/*.json` for every agent including `kiro_default`, plus workspace `.kiro/hooks` |
| `--no-interactive` without `--trust-all-tools` | v2 | only the hooks in the agent file; `~/.kiro/hooks` is ignored |
| `--no-interactive` with `--trust-all-tools` | v3 | as interactive |

So the connector writes both (built, live-tested on 3.13.0 with the shim): `~/.kiro/hooks/krewkal.json` for v3 (format `{version: v1, hooks: [{name, trigger, matcher, action: {type: command, command}, timeout}]}`), and a `krewkal` agent file set as the default agent for v2. Kiro rewrites an old-format agent file in place and adds a 10 s timeout to each hook (observed). The connector passes the v3 event name to the shim for both engines; the shim also accepts the v2 names (`preToolUse`, `postToolUse`, `userPromptSubmit`, `stop`, `agentSpawn`). The v3 engine also runs the default agent's hooks, so with the `krewkal` agent as default each v3 call is decided twice (observed; same outcome, counters count it twice). The previous default agent is restored on disconnect, and Kiro's `krewkal.json.bak` copy of the agent file is removed.

| Raw event | Normalized | Path | Notes |
|---|---|---|---|
| `SessionStart` (also `AgentSpawn`) | `session_start` | context | v3 fired `SessionStart`; `agentSpawn` did not fire in v2 headless runs (observed) |
| `UserPromptSubmit` | `user_prompt` | observe | fired on both engines (observed) |
| `PreToolUse` | `pre_tool` | policy | deny is exit 2 plus stderr on both engines (observed) |
| `PermissionRequest` | `permission_request` | policy | exit 2 denies (documented; read in v3 code, not run) |
| `PostToolUse` | `post_tool` | observe | |
| `Stop` | `stop` | observe | fired on both engines (observed) |
| `SubagentStop` | `subagent_stop` | observe | in the v3 trigger list (read in code, not run); carries `agent_id`, `agent_name` |
| `SessionEnd` | `session_end` | observe | in the v3 trigger list (read in code, not run) |

Deny behaviour (observed): exit 2 plus stderr blocks on v2 and v3, for shell calls, MCP calls and a v3 subagent's own shell call, and still under `--trust-all-tools`. A JSON `permissionDecision: "deny"` at exit 0 blocks on v3 only; v2 ignores it and runs the tool. **Exit 1, a timeout and a syntax error all fail open.** In v2, blocking one call in a parallel batch also cancels the other calls in that batch. A denied MCP call never reaches the MCP server.

Payloads (observed): `hook_event_name`, `cwd`, `session_id`, `tool_name`, `tool_input`, and `tool_use_id` on v3. There is no agent id, so `agent_id` is `unknown`, and a subagent's calls carry the parent's `session_id`. Plain stdout from prompt and session hooks reaches the model as context on both engines.

Open: the v3 code turns off all hooks in an untrusted workspace. Headless runs ran hooks without `--trust-workspace`; an interactive check with a TTY is still needed **[verify]**, and it is a proof-plan check because it is a possible bypass. Org `cloudConfigBases` hook directories exist in the v3 code **[verify]**. No managed lock is documented.

### 3.5 Kiro Crew

Kiro Crew 0.13.1 has one blocking hook (observed on the gateway path, `kirocrew spawn run`):

| Raw event | Normalized | Path | Notes |
|---|---|---|---|
| `PreToolUse` | `pre_tool` | policy | `<KIROCREW_HOME>/hooks.json`, matcher `*`, timeout 10 |

- **It fails closed.** Exit 2, exit 1 and a timeout all block. So the allow answer must be exit 0 with no output, well inside the timeout; any other result blocks.
- Payload: `hook_event_name`, `cwd`, `tool_name`, `tool_input`, `subagent_id`. There is no session id, so `session_id` is `unknown` and the session is never bound to a run by id. `agent_id` is the `subagent_id`.
- For shell calls `tool_name` is the command text itself, so the shim classifies by `tool_input.command` (section 2.2). MCP calls are `@server/tool`.
- Crew also loads the Kiro global hook file, but its `.*` matcher matched no tool in Crew, so those hooks never fired. Kiro Crew needs its own `hooks.json` entry.
- Posts and inbox still go through the KrewKal Crew App (MCP). `kirocrew setup --agent-only` copies the global MCP servers into its agent (`includeMcpJson: true`), and a gateway subagent reached an external MCP server (observed). The `memory_provider` seam exists only in Crew 0.14.0 and later; the connector version-gates the provider path and falls back to MCP only.

### 3.6 Identity summary

| Tool | `agent_id` on policy events | Per-agent caps |
|---|---|---|
| Claude Code | yes, inside subagents and teammates (observed) | enforced as reported |
| Codex | no | advisory |
| Cursor | no; a subagent is a new `conversation_id`, linked to its parent only after it finishes (observed in the CLI) | advisory; spawn cap counted on `preToolUse` `Task` |
| Kiro CLI | no; subagents share the parent `session_id` (observed) | advisory |
| Kiro Crew | `subagent_id` (observed); no session id | advisory |

## 4. Failure handling

| Path | Daemon unreachable, timeout, error, or invalid answer | Shim output |
|---|---|---|
| context | proceed | nothing on stdout, exit 0 |
| policy, governed workspace | deny | the fail-closed error in section 5: reason "KrewKal could not check this call, so it is blocked. Run `krewkal doctor`." on stderr and exit 2 (Cursor also gets the deny JSON on stdout) |
| policy, outside a governed workspace | self-protection, then proceed | the shim runs the built-in self-protection rules in its own process: a match is section 5's deny row with the daemon's reason text; anything else is the proceed row |
| observe | ignore | nothing, exit 0 |

A folder is governed when it or a parent has an applied policy. The shim reads this without the daemon from `$KREWKAL_HOME/governed/<hex SHA-256 of the workspace root path>`, which the daemon writes before it stores an applied policy and, on every start, for every policy already applied. A home with a store but no `governed/` folder yet counts as governed. A payload over 1 MiB, an empty payload, or one that cannot be normalized gets the fail-closed error in every folder, since self-protection cannot be checked without it. Every fallback writes one line to `shim.log` with its reason ([ADR 0031a](../adr/0031a-never-fail-closed-outside-a-governed-workspace.md)).

A kill file found by the shim denies every policy event and returns no context on context events, without asking the daemon.

What each tool does when the shim itself cannot answer (crash, missing binary, timeout), observed in the spike runs. This is why the fail-closed path is always stderr plus exit 2, and why the connector sets each tool's own failure switch:

| Tool | Exit 2 | Exit 1, crash, missing command | Timeout | Non-JSON stdout at exit 0 | Connector setting |
|---|---|---|---|---|---|
| Claude Code 2.1.353 | blocks | blocks only with `onFailure: "block"` | blocks only with `onFailure: "block"`; process killed | **runs the tool** | `onFailure: "block"`, `timeout: 10` |
| Kiro CLI 3.5.0 (v2 and v3) | blocks | **fails open** | **fails open** | context only | none exists, so every deny and error is exit 2 |
| Kiro Crew 0.13.1 | blocks | blocks | blocks | not tested | allow must be exit 0 inside the timeout |
| Cursor CLI 2026.11.22 | blocks | blocks only with `failClosed: true` | **[verify]** | permission hooks block on invalid JSON (documented) | `failClosed: true` on every policy hook |
| Codex | **[verify]** | **[verify]** | **[verify]** | **[verify]** | configuration only, not live-tested |

## 5. Answer formats

| Outcome | Claude Code `PreToolUse` | Codex `PreToolUse` | Cursor permission hooks | Kiro CLI and Kiro Crew `PreToolUse` |
|---|---|---|---|---|
| proceed | exit 0, no output (normal permission flow applies) | exit 0, no output | `{"permission": "allow"}` | exit 0, no output |
| deny, guide, confirm | `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "<reason and feedback>"}}`, exit 0 (observed to block) | same JSON as Claude Code (the documented preferred form) | `{"permission": "deny", "agent_message": "<reason and feedback>", "user_message": "<short reason>"}` | reason on stderr, exit 2 (observed; the JSON form works on Kiro v3 only) |
| fail-closed error | reason on stderr, exit 2 | reason on stderr, exit 2 | `{"permission": "deny", ...}` and exit 2 | reason on stderr, exit 2 |

If the shim cannot write a JSON answer in full (section 1, stdout rule), it falls back to the fail-closed error row.

- KrewKal never answers `allow` to Claude Code or Codex, so it never skips the tool's own permission prompt. Proceed means "no objection".
- `ask` and `defer` are not used at P0 ([decision.md](decision.md) section 6).
- Context answers: Claude Code `hookSpecificOutput.additionalContext`; Kiro CLI plain stdout (observed); Codex plain stdout **[verify]**; Cursor and Kiro Crew have no session context hook in this contract. For an active run the context holds the run line, a line asking agents to post findings and keep lessons, unread board posts and the workspace's approved lessons as quoted data ([mcp-tools.md](mcp-tools.md) sections 5.1 and 5.2, [ADR 0024](../adr/0024-lesson-injection-at-session-start.md), [ADR 0029](../adr/0029-push-board-posts-into-context.md)). Mid-run, only Claude Code `PostToolUse` carries pushed posts; the other tools' observe hooks print nothing. Cursor fires `sessionStart` in the CLI (section 3.3), but whether its answer reaches the model is not checked, so the Cursor connector does not use it.

## 6. Acceptance checks

- A captured payload for each (tool, raw event) in section 3, stored under `tests/fixtures/hooks/`, normalizes to an event that validates against `hook-event.schema.json`.
- For each tool, a deny decision renders to the exact format in section 5.
- With the socket missing, every policy fixture produces the tool's deny format and every context fixture produces empty output and exit 0.
- No path in the shim reads `KREWKAL_HOME` from the environment when `--home` is given.
- For every tool, an answer with exit 0 and non-empty stdout is a JSON object, except Codex and Kiro context answers. A JSON answer that is not valid JSON, or a failed stdout write, on the policy path becomes stderr plus exit 2.
- A Kiro Crew shell payload whose `tool_name` is the command text normalizes to `shell` with that command.
