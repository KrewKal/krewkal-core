# Trust boundary

Last updated: 2026-12-21. Status: **design**. Nothing here is built yet. The levels below are what the design can honestly claim once built; each one is confirmed or corrected by the live tool runs in [proof-plan.md](proof-plan.md) before it appears in any external copy. Threats and controls are in [threat-model.md](threat-model.md).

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
- Policy hooks fail closed where the tool supports it, so killing the daemon blocks the agent's next tool call on those tools.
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

`krewkal box run <tool>` starts the tool inside Strands Box with a profile generated from the policy file. Box is a preview and runs only on Apple silicon with macOS 15 or later and on Linux (ARM64, x86-64). Packs exist for Claude Code, Codex and Kiro among the tools we target, and none for Cursor. Box sends usage telemetry by default from outside the box; KrewKal starts it with telemetry off and `doctor` checks this.

What changes:

- The generated profile denies access to `~/.krewkal` and writes to the tools' settings ([box.md](contracts/box.md) section 2). The agent inside the box cannot reach those paths through the box's shell or Python.
- The local API has a decision socket and an admin socket ([local-api.md](contracts/local-api.md), [ADR 0006](adr/0006-core-sockets-store-and-keys.md), [ADR 0008](adr/0008-split-decision-and-admin-sockets.md), abuse-case fix X5). The Box profile allows only the decision socket, so a boxed tool cannot reach admin methods. How a boxed tool reaches the host socket at all is **[verify]**; if it cannot, the box run is advisory for posts and hooks and `doctor` says so.
- Destructive deletes and writes outside the profile grants are denied by the sandbox itself, so command-pattern evasion does not help.
- Each Box deny event becomes a signed incident record.

What does not change:

- Box limits the agent inside it. The developer can still run the tool outside Box.
- Native Read and Edit tools are bounded by sandbox grants, which come from the task scope; a wide scope is a wide grant.
- Network egress rules depend on what the Box profile language supports **[verify]**.

Honest level: **enforced against the agent inside the box** for the paths and sockets the profile denies; the per-tool hook levels in section 4 still apply to everything else.

## 4. Level per tool and install type

Sources: the product spec (section 3.7), vendor docs checked on 2026-12-21, and for Claude Code the facts in section 5. **[verify]** means the claim has not been confirmed against an official source or a live run, and it stays out of external copy until the live matrix confirms it.

| Tool | Hook path | User install | Managed install | Box install | Live-tested in this repo |
|---|---|---|---|---|---|
| Claude Code | Plugin with PreToolUse, `onFailure: "block"` (Claude Code v2.1.295 or later) | Guarded | Enforced for PreToolUse when the plugin is force-enabled in managed `enabledPlugins` with `allowManagedHooksOnly` | Hook levels as managed or user, plus profile denials enforced inside the box | Not yet |
| Codex CLI | `krewkal connect codex`: MCP and hooks; org `requirements.toml` | Guarded. New or changed project hooks are skipped until the user trusts their hash | Enforced for shell, `apply_patch` and local MCP tool calls only. Hosted tools (`WebSearch`) and MCP Apps are not covered. MCP hook errors fail open. Local command hook failure behaviour **[verify]** | As left, plus profile denials | Not live-tested (supported by configuration only) |
| Cursor agents window | `hooks.json` with `failClosed: true`, plus `mcp.json` | Guarded | Guarded. Dashboard-managed hooks do not take `failClosed`. File-based enterprise lock **[verify]** | No Box pack for Cursor | Not yet |
| Cursor terminal and CLI (P1) | Separate config, events and failure defaults | Guarded **[verify]** | Guarded at best **[verify]** | No Box pack | Not yet |
| Kiro CLI | `krewkal connect kiro` (new hook format) | Guarded **[verify]** | Guarded, no documented lock **[verify]** | As left, plus profile denials | Not yet |
| Kiro Crew | Existing KrewKal adapter, moving to `connectors/kirocrew` | Advisory until a blocking hook path is shown **[verify]** | Advisory **[verify]** | Not covered by a Box pack **[verify]** | Not yet |
| Strands SDK (P1, `krewkal-strands`) | In-process `InterventionHandler` with `on_error="deny"` | Fails closed in-process; the app's author can remove it | Same | Not applicable | Not yet |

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
| Egress deny | Guarded (pattern rules) | Enforced as a hook, evadable as a pattern | Depends on Box network rules **[verify]** |

## 5. Claude Code hook facts checked against the official docs

Checked on 2026-12-21 against `code.claude.com/docs` (pages: hooks, hooks-guide, agent-teams, permission-modes, permissions, settings-reference, tools-reference). "Confirmed" means the docs state it. "Confirmed by inference" means the docs imply it without stating it directly. Every item is still exercised in the live matrix, because docs and behaviour can differ.

| # | Spec item | Result | What the docs say |
|---|---|---|---|
| 1 | `onFailure: "block"` on command hooks, v2.1.295 or later | Confirmed | Values `"continue"` or `"block"` on `command` and `http` hooks from v2.1.295; on `mcp_tool` hooks from v2.1.328. With `"block"`, a failure does what exit code 2 does on that event |
| 2 | `onFailure` has no effect on Stop, SubagentStop, TaskCompleted, TeammateIdle | Confirmed | Also no effect on background (`async`, `asyncRewake`) command hooks |
| 3 | Default failure behaviour | Confirmed: fail open | Non-zero exits other than 2, start failures, invalid JSON and timeouts let the action proceed unless `onFailure` is `"block"`. Default command hook timeout is 600 seconds, so KrewKal sets a short explicit timeout on policy hooks |
| 4 | Hooks fire inside subagents with `agent_id` | Confirmed | Settings, managed and plugin hooks run inside subagents; tool events carry `agent_id` and `agent_type`. `agent_id` also identifies in-process teammates |
| 5 | PreToolUse deny under `bypassPermissions` **[verify]** | Confirmed (was [verify]) | hooks-guide, "Hooks and permission modes": a hook returning `permissionDecision: "deny"` blocks the tool even in `bypassPermissions` mode or with `--dangerously-skip-permissions`; PreToolUse hooks fire before any permission-mode check, in every mode |
| 6 | Exception to item 5 (new) | Confirmed; missing from the spec | permissions, "Precedence among rules, hooks, and mods": with no managed settings, no `managed-mcp.json` and no Team or Enterprise login (an API key or `CLAUDE_CODE_OAUTH_TOKEN` counts as no login), an installed mod can approve a call that a PreToolUse hook blocked. With any of those present, the built-in guard keeps the block. `doctor` must check this |
| 7 | PreToolUse fires on `SendMessage` **[verify]** | Confirmed by inference; live check still required | `SendMessage` is a built-in tool, and tool names are the strings used in hook matchers. permission-modes says a `SendMessage` can skip the auto-mode classifier review "if an allow rule matches `SendMessage` or a `PreToolUse` hook returns `"allow"`", which means PreToolUse runs on it. No page states it outright |
| 8 | A KrewKal hook must not return allow (new) | Confirmed; missing from the spec | Same passage as item 7: returning `"allow"` removes the classifier review of that message. More generally, `"allow"` skips permission prompts. KrewKal policy hooks return deny or no decision only |
| 9 | `SendMessage` cannot be removed with `disallowedTools` for in-process teammates | Confirmed | agent-teams: `SendMessage` and the Task tools Claude Code adds "stay available even when the list names them" |
| 10 | Mailbox path `~/.claude/teams/.../inboxes` | Confirmed | `~/.claude/teams/{team-name}/inboxes/{agent-name}.json`; task list in `~/.claude/tasks/{team-name}/`. Claude Code validates entries on read |
| 11 | Auto mode reviews `SendMessage` and treats relayed approvals as untrusted | Confirmed | Requires v2.1.222 or later; skipped when an allow rule or a PreToolUse allow applies (item 8) |
| 12 | Agent teams are experimental and off by default | Confirmed | Enabled with `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`. When enabled, a subagent Claude names launches as a teammate |
| 13 | Teammates' permission mode (new) | Confirmed | A new teammate starts with the lead's mode, including `bypassPermissions`. Item 5 means our deny still holds there |
| 14 | `TaskCreated`, `TaskCompleted`, `TeammateIdle` can block | Confirmed | Exit 2 or `decision: "block"` cancels task creation, keeps a task open, or keeps a teammate working |
| 15 | Spawn cap hook point (new) | Confirmed | `SubagentStart` is context only and cannot block. Subagents start through the `Agent` tool, which PreToolUse can match. The spawn cap uses PreToolUse on `Agent` |
| 16 | `allowManagedHooksOnly` and force-enabled plugins | Confirmed, with a condition the spec lacks | User, project, local and plugin hooks are blocked except plugins force-enabled in managed `enabledPlugins`. Plugins with a `command` source are disabled under this setting, force-enabled or not, unless `disableCommandPluginSources` is set to `false`. The KrewKal plugin must ship from a marketplace source type that survives this |
| 17 | `disableAllHooks` (new) | Confirmed | Set in any non-managed file (including a project's `.claude/settings.json`) it disables project and local hooks and, in most cases, user and plugin hooks. Managed hooks and force-enabled plugins keep running. `--settings '{"disableAllHooks": true}'` does the same for one run. This is threat-model abuse case X6 |
| 18 | Exit code 2 and deny precedence | Confirmed | Exit 2 blocks a PreToolUse call even if the hook also returns allow. Across hooks, precedence is deny, then defer, then ask, then allow. Deny rules in settings still apply whatever a hook returns |
| 19 | `ConfigChange` hook (new) | Confirmed | Fires when user, project, local or managed settings change and can block the reload (not for managed settings). Some changes take effect without running it, such as rules saved from a permission prompt in the same session. It can raise an alert; it cannot lock settings |
| 20 | Managed setting to block bypass mode (new) | Confirmed | `permissions.disableBypassPermissionsMode: "disable"` in managed settings. Optional for the managed template; item 5 already keeps our deny in bypass mode |

Still open for Claude Code: items 7 and 17 need a live run; macOS keychain access lists for the signing key need checking; the plugin marketplace source type must be chosen against item 16.

## 6. What no install type covers

- Root or kernel malware, and a malicious operator.
- Hosted tools that run on the vendor's side, and tools KrewKal does not hook.
- Commands run outside an agent session.
- Covert encoding inside normal-looking text.
- Coordination through files, branches or commits instead of the board.
- Windows at launch.
