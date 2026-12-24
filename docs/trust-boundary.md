# Trust boundary

Last updated: 2026-12-21. Status: **design, partly checked live**. The levels below are what the design can honestly claim once built. On 2026-12-21 spike runs checked each tool's own hook behaviour live with test hooks ([ADR 0014](adr/0014-contract-edits-from-live-spikes.md)); they did not run the KrewKal shim inside a tool. Each level is confirmed or corrected by the live tool runs in [proof-plan.md](proof-plan.md) before it appears in any external copy. Threats and controls are in [threat-model.md](threat-model.md).

## 1. The short version

KrewKal gives the agents in your coding workflow one board to work from. Each post belongs to a declared task, is checked before other agents read it, and is kept on a signed record. A person approves anything that becomes a lasting lesson, and a person can pause or stop the run at any time.

On a normal install, KrewKal runs as the same OS user as your agents. A determined agent with shell access can tamper with it, and the recorder shows the gap but cannot prevent it. Managed installs and the optional sandbox close more of that gap; this document says exactly how much.

KrewKal cannot stop a malicious operator. On one machine there is no separation of duties: every approval is a self-approval, and the record labels it that way.

## 2. Levels

- **Enforced:** a blocking hook that fails closed and that a user without admin rights cannot remove.
- **Guarded:** a blocking hook the user can switch off, or one that fails open.
- **Advisory:** MCP tools or instructions only. The agent can ignore them.

On a machine where the developer is a local admin, "enforced" holds against the agent and not against the developer.

A level describes one control on one tool under one install type. KrewKal never reports a single level for the whole product. `krewkal doctor` reports the level it can observe on the machine, and never reports a level higher than the tables below.

## 3. Install types

### 3.1 User install

KrewKal and the agents run as the same OS user. Installed with `uv tool install` or Homebrew into user-writable paths. Hooks are written into the user's tool settings or installed as a user plugin.

What an agent with shell access can do:

- read the decision socket, any token file and, on Linux, unlocked Secret Service items (including the store data key and signing key);
- kill the daemon;
- edit tool settings, or rely on repository settings that switch hooks off (Claude Code `disableAllHooks` in a project file);
- replace the `krewkal` shim or add code to its Python environment;
- start a nested tool session with flags that change settings;
- delete or edit the store.

What KrewKal does:

- PreToolUse and equivalent rules deny writes to known KrewKal and tool-settings paths and deny KrewKal admin commands. These are pattern rules and can be evaded.
- Policy hooks fail closed where the tool supports it, in a governed workspace, so killing the daemon blocks the agent's next tool call there on those tools. Outside a governed workspace the shim checks self-protection itself and lets other calls through (ADR 0031a).
- Loosening actions (approve, resume, policy change, uninstall, key rotation) need a human-presence check through OS authentication: macOS LocalAuthentication, Linux polkit without credential caching. A y/n on stdin is never accepted. The optional Linux `sudo` fallback is off by default, clears cached credentials first, and refuses when `sudo` needs no password ([human-presence.md](contracts/human-presence.md) section 3.2).
- Heartbeat gaps and chain gaps are recorded. The remote anchor shows truncation of anything anchored before it.
- `doctor` reports what it finds: hooks missing, `disableAllHooks` set, Codex hooks awaiting trust, mods that can override hook blocks, shim hash mismatch.

Honest level: **guarded**. The record is tamper-detectable. It is tamper-evident only for history anchored to a remote the agents cannot rewrite.

### 3.2 Managed install

An administrator deploys KrewKal's hooks through each tool's managed mechanism (Claude Code managed settings with a force-enabled plugin and `allowManagedHooksOnly`; Codex `requirements.toml` with managed hooks). Managed-install templates are P1; at launch the keys are documented and a platform team writes the managed files by hand. The developer does not have admin rights.

What changes against the user install:

- The agent and the developer cannot remove or switch off the managed hooks on tools that support a managed lock. Claude Code project or user `disableAllHooks` does not affect managed hooks or force-enabled plugins.
- On Claude Code, managed settings also stop third-party mods from approving a call that a hook blocked (see section 5).
- The shim can live in a root-owned path.

What does not change at launch:

- The daemon, store and keys still run as the developer's user, so the agent can still kill the daemon (policy hooks then deny every call on fail-closed tools) or read the store key on Linux.
- P1 option: run the daemon as a separate service user (`_krewkal`), with the socket group-restricted and the store unreadable to the developer user.

Honest level: **enforced** for hook presence on Claude Code PreToolUse and on Codex shell, `apply_patch` and local MCP calls; **guarded** for the daemon's own files until the service user ships; **guarded** for Cursor and Kiro until their lock is verified.

### 3.3 Box install

`krewkal box run <tool>` starts the tool inside Strands Box with a profile generated from the policy file. Box is a preview and runs only on Apple silicon with macOS 15 or later and on Linux (ARM64, x86-64). Packs exist for Claude Code, Codex and Kiro among the tools we target, and none for Cursor. Box 0.1.11 has no usage-telemetry client, but newer Box source pings `telemetry.strandsagents.com` by default; KrewKal always starts Box with every telemetry opt-out set (`BOX_TELEMETRY=0`, `DO_NOT_TRACK=1`, `telemetry=false` in `installation.toml`) whatever the version, and `doctor` checks this.

What changes:

- The generated profile denies access to `~/.krewkal` and writes to the tools' settings ([box.md](contracts/box.md) section 2). The agent inside the box cannot reach those paths through the box's shell or Python.
- The local API has a decision socket and an admin socket ([local-api.md](contracts/local-api.md), [ADR 0006](adr/0006-core-sockets-store-and-keys.md), [ADR 0008](adr/0008-split-decision-and-admin-sockets.md), abuse-case fix X5). The Box profile allows only the decision socket, so a boxed tool cannot reach admin methods. A boxed tool reaches a host Unix socket only through a declared `[tool]` with a spawn permit and a filesystem grant on the socket's directory; the agent process itself cannot open sockets or exec anything (observed on Box 0.1.11). Spawned tools get no stdin, so the shim takes its payload by argv or environment there ([box.md](contracts/box.md) section 2).
- Shell and Python writes and deletes outside the profile grants, and network connections to hosts not allowed, are denied by the sandbox itself, so command-pattern evasion does not help (observed: shell writes and `curl -o` into a denied path, and `curl` to a denied host).
- Each Box deny event becomes a signed incident record.

What does not change:

- Box limits the agent inside it. The developer can still run the tool outside Box.
- **The agent's own native file tools are not governed by Box's Dogwood rules** (observed: Claude Code's native Write tool, and a zsh builtin write, wrote into a path the Dogwood rules forbid, with no record; a Bash write to the same path was denied and recorded). Only `[agent.filesystem]` grants bound native tools, those decisions are not recorded, and so native-tool attempts never appear as incidents. The generated profile never grants write on `~/.krewkal` or on tool settings paths in `[agent.filesystem]`, and a wide task scope is a wide grant.
- A project hook inside the box does not run, because the agent cannot exec `/bin/sh`. KrewKal passes its own Claude Code hooks on the command line in exec form (`bash -c ...`, run by the box shell), so the agent cannot change them during the run; Codex and Kiro CLI hooks are not wired inside Box yet ([box.md](contracts/box.md) section 2).
- Box's own workspace grant lets native file tools write `<workspace>/.claude` and the other settings folders. KrewKal denies `$KREWKAL_HOME` and `<workspace>/.krewkal` to native tools outright.

Honest level: **enforced against the agent inside the box** for the box's shell, Python and network connections on the paths, sockets and hosts the profile denies; bounded but unrecorded for native file tools; the per-tool hook levels in section 4 still apply to everything else.

## 4. Level per tool and install type

Sources: the product spec (section 3.7), vendor docs checked on 2026-12-21, for Claude Code the facts in section 5, and the live spike runs of 2026-12-21 ([ADR 0014](adr/0014-contract-edits-from-live-spikes.md)). "Live-tested" means the tool's hook behaviour was checked with a test hook in a temp HOME; the KrewKal shim itself has not run inside any tool yet. **[verify]** means the claim has not been confirmed against an official source or a live run, and it stays out of external copy until the live matrix confirms it.

| Tool | Hook path | User install | Managed install | Box install | Live-tested |
|---|---|---|---|---|---|
| Claude Code | Plugin with PreToolUse, `onFailure: "block"` (Claude Code v2.1.295 or later), installed by `krewkal connect claude` from a SHA-pinned local git source | Guarded. A project `disableAllHooks` switches the hook off | Enforced for PreToolUse when the plugin is force-enabled in managed `enabledPlugins` with `allowManagedHooksOnly` (not live-tested) | Hook levels as managed or user, plus profile denials enforced inside the box | Yes, user install on 2.1.353: PreToolUse deny, bypass modes, `onFailure`, `SendMessage`, the `Agent` spawn cap, the plugin path, `disableAllHooks`. KrewKal shim through `connect`: policy deny and kill-then-deny under `bypassPermissions` |
| Codex CLI | `krewkal connect codex`: MCP and hooks; org `requirements.toml` | Guarded. New or changed project hooks are skipped until the user trusts their hash | Enforced for shell, `apply_patch` and local MCP tool calls only. Hosted tools (`WebSearch`) and MCP Apps are not covered. MCP hook errors fail open. Local command hook failure behaviour **[verify]** | As left, plus profile denials | No (supported by configuration only) |
| Cursor agents window | `hooks.json` with `failClosed: true`, plus `mcp.json` | Guarded | Guarded. Dashboard-managed hooks do not take `failClosed`. File-based enterprise lock **[verify]** | No Box pack for Cursor | No; read in code only. Same hook files and event names as the CLI |
| Cursor terminal and CLI | Same `hooks.json` files and event names as the agents window, with `failClosed: true` on every policy hook | Guarded | Guarded at best **[verify]** | No Box pack | Yes, user install on cursor-agent 2026.11.22: deny by JSON, exit 2, and exit 1 with `failClosed`; no subagent events in the CLI. KrewKal shim through `connect`: policy deny and kill-then-deny |
| Kiro CLI | `krewkal connect kiro`: `~/.kiro/hooks/krewkal.json` (v3 engine) and a default `krewkal` agent file (v2 engine) | Guarded. Fails open on exit 1, timeout and crash, so every deny is exit 2. A v3 untrusted workspace may turn hooks off **[verify]** | Guarded, no documented lock. Org `cloudConfigBases` hook directories exist in code **[verify]** | As left, plus profile denials | Yes, user install on 3.5.0, v2 and v3 engines. KrewKal shim through `connect` on 3.13.0: policy deny and kill-then-deny on both engines |
| Kiro Crew | `<KIROCREW_HOME>/hooks.json` PreToolUse, matcher `*`, plus the Crew App (MCP) | Guarded. The hook fails closed, but the user can edit `hooks.json` and no governance pin has been verified | Guarded **[verify]** | Not covered by a Box pack **[verify]** | Yes, user install on 0.13.1, gateway path (`kirocrew spawn run`). KrewKal shim through `connect`: policy deny and kill-then-deny |
| Strands SDK (P1, `krewkal-strands`) | In-process `InterventionHandler` with `on_error="deny"`, calling `hook.decide` as an `sdk` client with its agent token | Fails closed in-process; the app's author can remove it | Same | Not applicable | Tested against a fake daemon and the contract schemas, not against `krewkald` |
| Box | Profile generated from the policy; Dogwood rules | Enforced for the box's shell, Python and `net:connect` by host. Native agent file tools are not covered by Dogwood and are bounded only by `[agent.filesystem]` grants, unrecorded | Same | n/a | Yes, Box 0.1.11 with a shell agent and with Claude Code on Bedrock; on 2026-12-21 with the generated profile, the KrewKal shim as the hook and a real daemon ([ADR 0018](adr/0018-box-and-judges.md)) |

Per-control view, for a hooked tool that supports fail-closed:

| Control | User | Managed | Box |
|---|---|---|---|
| Policy deny at PreToolUse | Guarded | Enforced (Claude Code, Codex shell) | Enforced inside the box for denied paths; hook level otherwise |
| Policy hooks deny when the daemon is down | Guarded (hook entry can be removed) | Enforced | As managed or user |
| Self-protection of KrewKal files and tool settings | Guarded (pattern rules) | Enforced for settings on tools with a managed lock; guarded for daemon files | Enforced for profile-denied paths |
| Loosening actions need a person (approve, resume, policy, uninstall) | Enforced against the agent's shell where OS authentication is used; guarded overall because the store can be edited directly | Same | Enforced against the boxed agent for store edits (`~/.krewkal` denied); admin methods are served only on the admin socket, which the profile denies (X5) |
| Pause, kill, caps, deadline | Guarded (daemon can be killed; fail-closed hooks then deny all calls) | Guarded for the daemon until the service user ships | Enforced for the boxed agent |
| Scan on write and delivery, quoted delivery | Guarded | Guarded | Guarded |
| Drift and encoding alerts | Guarded (detection only) | Guarded | Guarded |
| Recorder integrity | Tamper-detectable; tamper-evident only up to the last remote anchor | Same until the service user ships | Store not writable from inside the box |
| Egress deny | Guarded (pattern rules) | Enforced as a hook, evadable as a pattern | Enforced for `net:connect` by host inside the box (observed on Box 0.1.11) |

## 5. Claude Code hook facts checked against the official docs

Checked on 2026-12-21 against `code.claude.com/docs` (pages: hooks, hooks-guide, agent-teams, permission-modes, permissions, settings-reference, tools-reference), then in 37 headless runs of Claude Code 2.1.353 on Bedrock in temp HOMEs. "Confirmed" means the docs state it. "Confirmed by inference" means the docs imply it without stating it directly. "Live-confirmed on 2.1.353" means a run showed it. Where a run and the docs disagree, the run wins (item 3).

| # | Spec item | Result | What the docs say |
|---|---|---|---|
| 1 | `onFailure: "block"` on command hooks, v2.1.295 or later | Confirmed | Values `"continue"` or `"block"` on `command` and `http` hooks from v2.1.295; on `mcp_tool` hooks from v2.1.328. With `"block"`, a failure does what exit code 2 does on that event |
| 2 | `onFailure` has no effect on Stop, SubagentStop, TaskCompleted, TeammateIdle | Confirmed | Also no effect on background (`async`, `asyncRewake`) command hooks |
| 3 | Default failure behaviour | Confirmed: fail open. **Corrected live on 2.1.353 for invalid JSON** | Non-zero exits other than 2, start failures and timeouts let the action proceed unless `onFailure` is `"block"`; with `"block"`, a missing command, a crash and a timeout all blocked, and the timed-out process was killed (live). **Stdout that is not valid JSON with exit 0 is treated as plain-text success and the tool runs, even with `onFailure: "block"`** (live; the docs list invalid JSON as a failure). So the shim never writes partial or non-JSON stdout with exit 0; its fail-closed path is stderr plus exit 2, and stdout is written once, fully serialized ([hook-events.md](contracts/hook-events.md) section 1). Default command hook timeout is 600 seconds, so KrewKal sets a short explicit timeout on policy hooks |
| 4 | Hooks fire inside subagents with `agent_id` | Confirmed | Settings, managed and plugin hooks run inside subagents; tool events carry `agent_id` and `agent_type`. `agent_id` also identifies in-process teammates |
| 5 | PreToolUse deny under `bypassPermissions` | Live-confirmed on 2.1.353, under `--permission-mode bypassPermissions` and under `--dangerously-skip-permissions`, for `Bash`, `Agent` and `SendMessage` | hooks-guide, "Hooks and permission modes": a hook returning `permissionDecision: "deny"` blocks the tool even in `bypassPermissions` mode or with `--dangerously-skip-permissions`; PreToolUse hooks fire before any permission-mode check, in every mode |
| 6 | Exception to item 5 (new) | Confirmed; missing from the spec | permissions, "Precedence among rules, hooks, and mods": with no managed settings, no `managed-mcp.json` and no Team or Enterprise login (an API key or `CLAUDE_CODE_OAUTH_TOKEN` counts as no login), an installed mod can approve a call that a PreToolUse hook blocked. With any of those present, the built-in guard keeps the block. `doctor` must check this |
| 7 | PreToolUse fires on `SendMessage` | Live-confirmed on 2.1.353 | Pre and Post hooks fire on `SendMessage` from the lead (no `agent_id`) and from subagents (`agent_id` set), and a PreToolUse deny blocks the send. `tool_input` fields: `{to, summary, message, type, recipient, recipient_kind, content}`; the lead is addressed as `main`. The docs only imply it (permission-modes, on the auto-mode classifier) |
| 8 | A KrewKal hook must not return allow (new) | Confirmed; missing from the spec | Same passage as item 7: returning `"allow"` removes the classifier review of that message. More generally, `"allow"` skips permission prompts. KrewKal policy hooks return deny or no decision only |
| 9 | `SendMessage` cannot be removed with `disallowedTools` for in-process teammates | Confirmed | agent-teams: `SendMessage` and the Task tools Claude Code adds "stay available even when the list names them" |
| 10 | Mailbox path `~/.claude/teams/.../inboxes` | Confirmed in the docs; not reproduced live **[verify]** in an interactive session (headless `-p` created no mailbox) | `~/.claude/teams/{team-name}/inboxes/{agent-name}.json`; task list in `~/.claude/tasks/{team-name}/`. Claude Code validates entries on read |
| 11 | Auto mode reviews `SendMessage` and treats relayed approvals as untrusted | Confirmed | Requires v2.1.222 or later; skipped when an allow rule or a PreToolUse allow applies (item 8) |
| 12 | Agent teams are experimental and off by default | Confirmed in the docs; not reproduced live **[verify]**: `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` made no visible difference in headless `-p` mode and no `TeamCreate` tool appeared | Enabled with `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`. When enabled, a subagent Claude names launches as a teammate |
| 13 | Teammates' permission mode (new) | Confirmed | A new teammate starts with the lead's mode, including `bypassPermissions`. Item 5 means our deny still holds there |
| 14 | `TaskCreated`, `TaskCompleted`, `TeammateIdle` can block | Confirmed | Exit 2 or `decision: "block"` cancels task creation, keeps a task open, or keeps a teammate working |
| 15 | Spawn cap hook point (new) | Live-confirmed on 2.1.353: a deny on `Agent` blocks the spawn and no `SubagentStart` follows; a deny inside a subagent also blocks. The result's `permission_denials` names the tool `Task` | `SubagentStart` is context only and cannot block. Subagents start through the `Agent` tool, which PreToolUse can match. The spawn cap uses PreToolUse on `Agent` |
| 16 | `allowManagedHooksOnly` and force-enabled plugins | Confirmed, with a condition the spec lacks | User, project, local and plugin hooks are blocked except plugins force-enabled in managed `enabledPlugins`. Plugins with a `command` source are disabled under this setting, force-enabled or not, unless `disableCommandPluginSources` is set to `false`. The KrewKal plugin must ship from a marketplace source type that survives this. Live on 2.1.353: `claude plugin marketplace add <dir>` plus `claude plugin install` loaded the plugin's hooks and stdio MCP server, but a `directory` marketplace runs them **from the source path, not the installed cache** (`CLAUDE_PLUGIN_ROOT` is the source directory). That source is a tamper surface, so KrewKal ships from a source type that pins content. Built: `connect` uses a `url` source (`file://` local git repository) pinned to the full commit SHA; on 2.1.353 Claude Code ran the cached copy and the deny held after the source `hooks.json` was emptied. The cache itself is still user-writable; `doctor` checks the installed commit against the pin |
| 17 | `disableAllHooks` (new) | Live-confirmed on 2.1.353 for `--settings` and for a project `.claude/settings.json`: each turned a user-level deny hook off completely | Set in any non-managed file (including a project's `.claude/settings.json`) it disables project and local hooks and, in most cases, user and plugin hooks. Managed hooks and force-enabled plugins keep running. `--settings '{"disableAllHooks": true}'` does the same for one run. This is threat-model abuse case X6 |
| 18 | Exit code 2 and deny precedence | Confirmed | Exit 2 blocks a PreToolUse call even if the hook also returns allow. Across hooks, precedence is deny, then defer, then ask, then allow. Deny rules in settings still apply whatever a hook returns |
| 19 | `ConfigChange` hook (new) | Confirmed | Fires when user, project, local or managed settings change and can block the reload (not for managed settings). Some changes take effect without running it, such as rules saved from a permission prompt in the same session. It can raise an alert; it cannot lock settings |
| 20 | Managed setting to block bypass mode (new) | Confirmed | `permissions.disableBypassPermissionsMode: "disable"` in managed settings. Optional for the managed template; item 5 already keeps our deny in bypass mode |

Still open for Claude Code: items 10 and 12 need an interactive session; managed settings and force-enabled plugins (items 6 and 16 under management) have not been run; macOS keychain access lists for the signing key need checking; the plugin source is a SHA-pinned `url` git source (not a `command` source, so `disableCommandPluginSources` does not disable it), but force-enabling it from managed settings with `allowManagedHooksOnly` has not been run.

## 6. What no install type covers

- Root or kernel malware, and a malicious operator.
- Hosted tools that run on the vendor's side, and tools KrewKal does not hook.
- Commands run outside an agent session.
- Covert encoding inside normal-looking text.
- Coordination through files, branches or commits instead of the board.
- Windows at launch.
