# Local API

Contract: `krewkal.local_api/1`. Owner: core. Status: built for `daemon.health`, `agent.register`, `agent.leave`, `run.*`, `hook.decide`, `hook.context`, `approval.list|grant|deny`, `policy.status|diff|apply` and `recorder.verify` ([ADR 0012](../adr/0012-phase-1-integration.md)), `post.create`, `inbox.read`, `lesson.*` and `board.read` ([ADR 0016](../adr/0016-board-inbox-lessons-and-mcp-server.md)), `connector.connect`, `connector.disconnect`, `doctor.fix` and `uninstall` ([ADR 0017](../adr/0017-connectors-and-install.md)), and `judge.*` and `box.*` ([ADR 0018](../adr/0018-box-and-judges.md)), and `surfaces.*` ([ADR 0025](../adr/0025-value-surfaces.md)); the other methods answer `method_not_found` with `planned: true` until their owners register them. Design records: [ADR 0003](../adr/0003-local-daemon-and-unix-socket.md), [ADR 0006](../adr/0006-core-sockets-store-and-keys.md).

The daemon `krewkald` serves one API on two Unix domain sockets: a decision socket for agent-side clients and an admin socket for the person's tools ([ADR 0006](../adr/0006-core-sockets-store-and-keys.md), threat model X5). The hook shim, the MCP server, the CLI, the SDK adapter and the console's server side all use it. Nothing listens on a TCP port except the console on 127.0.0.1 ([cli.md](cli.md) `console`), and the console talks to the same daemon in-process.

## 1. Socket

- Two sockets ([ADR 0006](../adr/0006-core-sockets-store-and-keys.md), [ADR 0008](../adr/0008-split-decision-and-admin-sockets.md), threat model X5):
- **Decision socket** `$KREWKAL_HOME/run/krewkald.sock`: client kinds `shim`, `mcp`, `sdk`.
- **Admin socket** `$KREWKAL_HOME/run/krewkald-admin.sock`: client kinds `cli`, `console`.
- `$KREWKAL_HOME/run/` is mode 0700, each socket is mode 0600, all owned by the daemon's user. The sockets are created with mode 0600 from the start (umask), not changed afterwards.
- **Long home paths.** When `$KREWKAL_HOME/run/krewkald-admin.sock` would be longer than 103 bytes (the `AF_UNIX` limit on macOS is 104, on Linux 108), both sockets move to `$XDG_RUNTIME_DIR/krewkal/<tag>/` when `XDG_RUNTIME_DIR` is an absolute 0700 directory of this user, otherwise `/tmp/krewkal-<uid>/<tag>/`. `<tag>` is the first 12 hex characters of the SHA-256 of the home path. Both directory levels are created 0700 and refused (daemon does not start) when they are a symbolic link, owned by another user, or group- or world-accessible. The pid file and all other files stay under `$KREWKAL_HOME/run/`. Every client computes the same path from the home path and the environment; the daemon and its clients must agree on `XDG_RUNTIME_DIR` when the home path is long ([ADR 0006](../adr/0006-core-sockets-store-and-keys.md), amendment).
- A method is served on a socket only if its "Who" column (section 3) lists a client kind of that socket, and the declared `client.kind` must be one of that socket's kinds. Anything else fails with `not_permitted` and `data.socket`. So the decision socket never serves start, resume, approvals, policy, keys, judge, connect or uninstall; a Box profile allows only the decision socket.
- On start the daemon refuses to run if `$KREWKAL_HOME` or `run/` is group- or world-writable, or owned by another user.
- **Peer check.** On each connection the daemon reads the peer's credentials (`SO_PEERCRED` on Linux, `getpeereid` / `LOCAL_PEERCRED` on macOS) and closes the connection unless the peer uid equals the daemon uid. The peer pid is recorded where the OS gives it.
- There is no bearer token in a file. The socket permission and the peer check are the access control. On a user install, an agent running as the same user passes both; section 4 and the trust boundary say what that means.

## 2. Framing

- JSON-RPC 2.0, one request per line (UTF-8 JSON, `\n` terminated), one response per line.
- At most 1 MiB per message. Larger input closes the connection after a `too_large` error.
- The shim opens one connection per hook call. The MCP server, SDK and CLI may keep a connection open and send requests in sequence; responses come in request order.
- Every request has `params.client`: `{"kind": "shim" | "mcp" | "cli" | "sdk" | "console", "version": "<client version>"}`.
- Time limit per request: 1.5 s for `hook.*`, 30 s for everything else except methods that wait for a presence check (120 s).

## 3. Methods

"Who" lists the client kinds allowed to call. "Token" means the call must carry `params.agent_token` from `agent.register`. "Presence" means the daemon runs the human-presence check ([human-presence.md](human-presence.md)) before acting; the caller cannot supply a result for it.

| Method | Who | Token | Presence | Params | Result |
|---|---|---|---|---|---|
| `daemon.health` | all | no | no | none | `{status, uptime_s, chain_head_seq, runs_active}` |
| `hook.decide` | shim, sdk | shim: no; sdk: yes | no | `{event, agent_token?}` (hook-event.schema.json) | decision.schema.json |
| `hook.context` | shim | no | no | `{event}` | `{context: string}` (at most 9,000 characters; empty when nothing applies). For an active run at session or subagent start: the run line, a line asking agents to post findings and keep lessons, unread board posts ([mcp-tools.md](mcp-tools.md) section 5.2) and approved lessons for the workspace (section 5.1). For a `post_tool` event (sent by the shim after a Claude Code `PostToolUse`): only a digest of new board posts when one is due, at most 4,000 characters, else empty |
| `agent.register` | mcp, sdk | no | no | `{tool, session_id, reported_agent_id, agent_type?, model?, cwd}` | `{agent_ref, agent_token, run_id, task_id, scope_write, scope_scratch, channels}` |
| `agent.leave` | mcp, sdk | yes | no | none | `{agent_ref, status: "revoked"}`; revokes the caller's own membership and tokens when its session ends, so it stops counting toward `max_agents` (ADR 0022) |
| `run.start` | cli, console | no | yes | `{workspace, task_path}` | run.schema.json |
| `run.status` | all | optional | no | `{run_id?, workspace?}` | run.schema.json |
| `run.pause` | cli, console, mcp, sdk | optional | no | `{run_id, reason?}` | run |
| `run.kill` | cli, console, mcp, sdk | optional | no | `{run_id, reason?}` | run, plus `summary` ([surfaces.md](surfaces.md) section 2, or null) |
| `run.resume` | cli, console | no | yes | `{run_id}` | run |
| `run.end` | cli, console | no | yes (ADR 0020 paused, ADR 0028 active) | `{run_id}` | run, plus `acceptance_check {advisory, passed, criteria, covered, message}` (policy.md section 7) and `summary` ([surfaces.md](surfaces.md) section 2, or null) |
| `post.create` | mcp, sdk | yes | no | `{post: post_input}` | `{post_id, thread_id, scan, redacted}` |
| `inbox.read` | mcp, sdk | yes | no | `{cursor?, limit?, thread_id?}` | `{items, next_cursor, more, text}`; `text` starts with the preamble ([mcp-tools.md](mcp-tools.md) section 3) |
| `lesson.keep` | mcp, sdk | yes | no | `{lesson}` | `{lesson_id, status: "proposed", scan}` |
| `lesson.recall` | mcp, sdk | yes | no | `{query?, limit?}` | `{items, text}` |
| `lesson.promote` | cli, console | no | yes | `{lesson_id}` | `{lesson_id, status: "approved"}` |
| `lesson.reject` | cli, console | no | no | `{lesson_id}` | `{lesson_id, status: "rejected"}`; also withdraws an approval |
| `lesson.list` | cli, console | no | no | `{status?, lesson_id?}` | `{items}`: lessons with full text, `content_sha256`, scan and status |
| `board.read` | cli, console | no | no | `{run_id? \| workspace?, thread_id?, after?, limit?, include_withheld_text?}` | `{run_id, items, next_cursor}`: stored posts with `withheld`, `copy_of`, `copy_depth`; text of withheld posts only with `include_withheld_text` |
| `approval.list` | cli, console | no | no | `{run_id?}` | `{items}` |
| `approval.grant` | cli, console | no | yes | `{approval_id}` | `{approval_id, granted_at}` |
| `approval.deny` | cli, console | no | no | `{approval_id}` | `{approval_id}` |
| `policy.status` | all | optional | no | `{workspace}` | `{approved_sha256, file_sha256, policy_version, matches}` |
| `policy.diff` | cli, console | no | no | `{workspace}` | `{added, removed, changed, settings, mode_changes, version, file_matches_approved, summary}` (policy.md section 3.1) |
| `policy.apply` | cli, console | no | yes | `{workspace}` | `{policy_version, sha256}` |
| `alert.list` | cli, console | no | no | `{run_id?, since?}` | `{items}` |
| `recorder.verify` | cli, console | no | no | `{from_seq?, anchors: bool}` | verify report ([recorder.md](recorder.md) section 7) |
| `recorder.export` | cli, console | no | only for scrub preset `none` | `{run_id, scrub: "standard" \| "strict" \| "none", out_path}` | `{bundle_id, path, manifest_sha256}` |
| `judge.status` | cli, console | no | no | none | `{enabled, profiles: [{name, type, healthy, breaker}], decider}` |
| `judge.add`, `judge.remove`, `judge.set_key` | cli | no | yes | `{name, profile?}` ([judge.md](judge.md) section 1) | `{name, config_sha256}` |
| `judge.allowed_hosts` | cli | no | yes | `{add?: [host], remove?: [host]}` | `{allowed_hosts}` |
| `judge.test` | cli | no | no | `{name}` | `{ok, latency_ms, error?, verdict?}` |
| `judge.decider_install` | cli | no | yes | `{model?, licence_accepted: true}` | `{state: "installing", step}`; the install runs in the background and `judge.decider_status` gives `install: {state, model, revision, lock_sha256}` when done |
| `judge.decider_serve`, `judge.decider_stop`, `judge.decider_status` | cli | no | no | none | `{state, port?, model?, pid?, error?}`; status adds `install` |
| `connector.connect` | cli | no | yes (not for `dry_run`) | `{tools, scope, dry_run, bins?, workspace?, kirocrew_home?}` (`tool` accepted for one) | `{dry_run, scope, mcp, results: [{tool, ok, live_tested, files_changed, changes, level, checks, error?}]}` |
| `connector.disconnect` | cli | no | yes (not for `dry_run`) | `{tools?, dry_run, bins?}`; no tools means every connected tool | `{dry_run, results: [{tool, ok, files_changed, changes, error?}]}` |
| `doctor.fix` | cli | no | yes | `{tools?, bins?, kirocrew_home?}` | `{repaired, errors}` |
| `uninstall` | cli | no | yes | `{keep_data, bins?}` | `{results, keep_data, stopping}`; the daemon stops itself after answering |
| `box.profile` | cli | no | no | `{run_id \| workspace, tool, print?}` | `{profile, profile_dir, profile_sha256, notes, files?}` |
| `box.run` | cli | no | yes | `{run_id \| workspace, tool, args}` | launch spec `{argv, env, cwd, box_home, profile, profile_sha256, notes, run_id, tool, telemetry}`; the CLI runs Box in the person's terminal ([box.md](box.md)) |
| `box.ingest` | cli | no | no | `{run_id \| workspace, tool, records_path?, final?}` | `{ingested, denies, duplicates, permits, malformed, run_id}` |
| `recorder.init` | cli | no | yes | none | `{chain_id, key_id}`; refused once a chain exists |
| `recorder.rotate_key` | cli | no | yes | none | `{old_key_id, new_key_id}` |
| `recorder.anchor_set` | cli | no | yes | `{remote, branch}` | `{remote, branch}` |
| `recorder.anchor_push`, `recorder.anchor_status` | cli, console | no | no | none | `{last_anchor_seq, last_anchor_at}` |
| `usage.report` | shim | no | no | see [report.md](report.md) section 6 | `{run_id, recorded}`; numbers only, written as `usage.recorded` |
| `trial.start` | cli | no | yes (`policy_apply`) | `{workspace, days}` | the trial object ([report.md](report.md) section 6) |
| `trial.status` | cli, console | no | no | `{workspace}` | `{workspace, trial, policy, policy_version}` |
| `trial.end` | cli, console | no | no | `{workspace, reason?, rules_enforced?}` | the trial object |
| `surfaces.status` | cli, console | no | no | none | notification settings and status line state ([surfaces.md](surfaces.md) section 6) |
| `surfaces.configure` | cli | no | yes (`surfaces_change`) | `{notify?, notify_lessons?, run_summary?, quiet_hours?}` | the settings and `config_sha256` |
| `surfaces.statusline` | cli | no | yes (not for `dry_run` or when nothing would change) | `{action: install\|remove, dry_run}` | `{status, changed, path, snippet}` |
| `surfaces.notify_test` | cli | no | no | none | `{shown, reason}` |

Rules:

- `run.pause` and `run.kill` are open to agents through MCP and the SDK on purpose: stopping is always allowed. With a token, only the caller's own run can be paused or killed.
- **`hook.decide` from an SDK adapter** (`krewkal-strands` `KrewKalGuard`, method name in its `DECIDE_METHOD` constant). The caller declares client kind `sdk` and must send the `agent_token` from `agent.register`; without one the call fails with `token_invalid`. The event's `tool` and `session_id` must match the token's membership, otherwise `not_permitted`. The decision is made for the token's run, not for the run that covers `event.cwd`. After a kill or an end the token is revoked and the call fails with `token_revoked`; the adapter treats every error as a deny (`on_error="deny"`). There is no separate `sdk.decide` method.
- **`run.status` from an SDK adapter** with `{agent_token}` answers the token's run. After a kill it fails with `token_revoked`, which the adapter reads as "run no longer active" and denies.
- **Connector parameters.** `bins` maps tool binary names (`claude`, `kiro-cli`, `kirocrew`, `cursor-agent`, `codex`, `git`) to absolute paths the CLI found on the person's PATH; the daemon accepts only those names, as existing executable files, and puts them in the presence facts. One presence check covers every tool in the call. Each connected, disconnected or repaired tool gets a `tool.connected` record (`krewkal.connector.tool`, `krewkal.connector.action`, `krewkal.connector.files`).
- A method not listed for a client kind fails with `not_permitted`.
- Methods that change policy, approvals, lessons' approval state, judge configuration, connected tools or keys exist only for `cli` and `console`, and all of them need presence.
- A command that needs presence always goes through one of the methods above: the daemon runs the presence check and then makes the change. The CLI never writes tool settings, keys, judge configuration or the anchor setting itself.
- `client.kind` is self-declared. It limits mistakes, not attackers: an agent with shell access can claim to be `cli`. What it cannot do is complete a presence check.

## 4. What the socket does and does not protect

| Threat | Covered |
|---|---|
| Another local user | yes: directory and socket modes, plus the peer uid check |
| A process on the network | yes: no TCP listener for the API |
| An agent running as the same user | **no**. It can call any method. Methods that lower safety still need a person at the OS prompt. Self-protection rules deny known `krewkal` admin commands and writes to `$KREWKAL_HOME`, and these can be evaded. |

## 5. Errors

JSON-RPC errors. `error.data` is `{"code": "<name>", ...details}`.

| Number | Name | Meaning |
|---|---|---|
| -32700 | `parse_error` | not valid JSON |
| -32600 | `invalid_request` | not a JSON-RPC 2.0 request |
| -32601 | `method_not_found` | unknown method; `data.planned: true` for a listed method whose handler is not in this build |
| -32602 | `invalid_params` | params fail the method's schema |
| -32603 | `internal` | daemon error; on policy and board paths the caller treats this as deny |
| 1001 | `run_not_found` | |
| 1002 | `run_not_active` | `data.state` gives the state |
| 1003 | `deadline_passed` | |
| 1004 | `cap_exceeded` | `data.cap` names the cap |
| 1005 | `policy_denied` | `data.decision` is the decision |
| 1006 | `policy_guided` | `data.decision` carries `feedback` |
| 1007 | `approval_pending` | `data.approval_id` |
| 1008 | `presence_required` | presence check could not run (no mechanism available) |
| 1009 | `presence_failed` | the person cancelled or authentication failed |
| 1010 | `token_invalid` | |
| 1011 | `token_revoked` | |
| 1012 | `scan_rejected` | `data.families` |
| 1013 | `task_mismatch` | post `task_id` is not the run's |
| 1014 | `task_invalid` | `data.problems` |
| 1015 | `too_large` | |
| 1016 | `not_permitted` | method not open to this client kind, or a token for another run |
| 1017 | `policy_unapproved` | no applied policy for the workspace |
| 1018 | `run_exists` | |
| 1019 | `recorder_unavailable` | the chain could not be appended |
| 1020 | `timeout` | the request ran past its time limit |
| 1021 | `box_missing` | no `box` binary at or above the pinned version |
| 1022 | `box_unsupported_platform` | Box does not run here, or the Box home path is too long |
| 1023 | `box_no_pack` | Box ships no pack for the tool (Cursor) |
| 1024 | `box_telemetry_on` | Box telemetry could not be confirmed off |

## 6. Acceptance checks

- A connection from a different uid is closed before any request is read (test with a second user in a container).
- The daemon refuses to start when `$KREWKAL_HOME/run` is mode 0755.
- Every method listed only for `cli` or `console` fails with `not_permitted` on the decision socket, for every decision-socket client kind.
- Every method rejects a client kind it does not list.
- `hook.decide` from an `sdk` client without a token fails with `token_invalid`; with a token for another session, `not_permitted`; after `run.kill`, `token_revoked`.
- `run.resume` from a test client with no presence mechanism returns `presence_required`, never success.
- A 1 MiB + 1 byte line is rejected with `too_large`.
