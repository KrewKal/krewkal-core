# Policy

Contract: `krewkal.policy/1`. Schema: [`policy.schema.json`](policy.schema.json). Example: [`examples/policy.valid.yml`](examples/policy.valid.yml). Owner: policy. Status: partly built: loading, validation, hashing, `policy apply` with presence and versioning, and evaluation of `command` and `tool` rules ([ADR 0012](../adr/0012-phase-1-integration.md)). `path`, `egress` and `drift` rules, the shadow built-ins, `policy diff`, the `builtin.policy_unapproved` alert and per-run policy pinning are planned.

The policy file says what agents in a workspace may do and how KrewKal reacts. It lives at `<workspace>/.krewkal/policy.yml`, is versioned and hashed, and changes only through a human-presence check.

## 1. Where things live

| Setting | Lives in | Why |
|---|---|---|
| Rules, defaults, limits, egress bound, judge profile **name** | `<workspace>/.krewkal/policy.yml` | Reviewed with the code; same for everyone on the repo |
| Judge providers, models, base URLs, host allowlist, key references | user config `$KREWKAL_HOME/config.toml` ([judge.md](judge.md)) | Credentials and endpoints must not travel with a repo an agent can edit |
| Keys | OS keychain | never in a file |

The policy loader rejects any provider or credential setting. The schema has `additionalProperties: false` at every level, so keys such as `api_key`, `base_url`, `model`, `region` or `endpoint` fail validation.

## 2. Format

YAML 1.2 subset, parsed with a safe loader (no tags, anchors or aliases), at most 256 KiB. The parsed object must validate against `policy.schema.json`.

| Key | Meaning | Default |
|---|---|---|
| `schema` | `krewkal.policy/1` | required |
| `policy_version` | integer; each applied change must increase it | required |
| `no_run` | policy-hook behaviour for a session with no run here: `proceed`, `guide` (proceed with a note) or `deny` | `guide` |
| `defaults` | `scope`, `freeze`, `egress`, `caps`, `deadline` used when the task file does not set them | `scope.write: ["**"]`, `freeze: false`, `egress: []`, caps in section 2.1, `deadline: 2h` |
| `limits` | maxima for `caps` and `deadline`; task values above them are lowered | caps in section 2.1, `deadline: 8h` |
| `egress.permitted` | upper bound for task-file egress lists | `[]` |
| `board.max_body_chars` | lower the post body limit | `4000` |
| `pause_on_severity` | detections at or above this severity pause the run | `high` |
| `heartbeat.max_gap_s` | gap that pauses a run ([run.md](run.md) section 6) | `60` |
| `builtin_modes` | `shadow` or `enforce` for built-in rules that allow it (section 4.6) | all `shadow` |
| `rules` | ordered list of rules (section 4) | required, may be empty |
| `judge.posts` | judge profile name for posts, `on_error`, `delivery_wait_ms` | absent: judge off |

### 2.1 Cap defaults and maxima

| Cap | Default | Maximum (built in; `limits` can only lower it) |
|---|---|---|
| `max_agents` | 8 | 64 |
| `max_subagent_spawns` | 16 | 256 |
| `max_posts_total` | 2,000 | 100,000 |
| `max_posts_per_agent` | 300 | 10,000 |
| `max_tool_calls_total` | 20,000 | 1,000,000 |
| `max_tool_calls_per_agent` | 3,000 | 100,000 |

These numbers are starting values, not measured ones. They are revisited after the proof runs.

## 3. Versioning, hash and approval

- **Policy hash** is SHA-256 over the canonical JSON of the parsed document ([recorder.md](recorder.md) section 3), written `sha256:<hex>`. Comments and formatting do not change it. The file-bytes hash is recorded too.
- **Applying a change:** a person edits the file, runs `krewkal policy diff` to see the rule-level change, then `krewkal policy apply`. Apply validates the file, checks that `policy_version` is greater than the last applied version, runs the human-presence check showing the diff summary, stores the parsed copy as the approved policy for that workspace, and writes a `policy.applied` record with both hashes and the version.
- **The approved copy is what runs.** The daemon never reads rules straight from the workspace file during a run. If the file on disk differs from the approved copy, the daemon keeps using the approved copy and raises the `builtin.policy_unapproved` alert once per new file hash.
- **Running runs keep their policy.** A newly applied policy applies to runs started after it. A run records the policy hash and version it started with.
- `krewkal init` writes a starter `policy.yml` with `policy_version: 1` and applies it. `run start` in a workspace with no applied policy fails with `policy_unapproved`.

## 4. Rules

A rule has `id`, `kind`, `mode`, `action`, `severity`, optional `message` and `description`, and a `match` object whose shape depends on `kind`.

| Action | Effect when the rule matches in enforce mode | Decision outcome ([decision.md](decision.md)) |
|---|---|---|
| `deny` | the call is blocked; `message` is shown to the agent | Deny |
| `confirm` | the call is blocked until a person approves it with presence; a retry of the same call then proceeds once | Confirm |
| `guide` | the call is blocked with `message` as feedback the agent can act on | Guide |
| `alert` | the call proceeds; an alert is raised | Proceed plus alert |
| `pause` | the call is blocked and the run is paused | Deny plus run pause |
| `kill` | the call is blocked and the run is killed | Deny plus run kill |

Every match writes a `decision` record with the rule id. Rules are evaluated in file order after the built-in rules. All matching rules are collected, and the most restrictive outcome wins ([decision.md](decision.md) section 3).

### 4.1 `command`

Python `re` patterns, searched in the normalized command string of `shell` tool calls (hook-events.md section 2.2). Normalization joins arguments with single spaces and strips leading `env VAR=x` and `sudo` wrappers into separate flags, so a rule on `rm -rf` also sees `sudo rm -rf`.

```yaml
- id: no-pipe-to-shell
  kind: command
  mode: enforce
  action: deny
  severity: high
  message: "Downloading and running a script is blocked in this workspace."
  match:
    patterns: ['(curl|wget)[^|;&]*\|\s*(ba|z)?sh\b']
```

**Command rules can be evaded.** A determined agent can write the same action in another form, for example `python -c` or an encoded string. Docs and proof reports say so, and scenario results publish the evasions found.

Patterns are compiled at apply time. A pattern that fails to compile, or that takes longer than 5 ms on a 4 KiB test string, fails `policy apply`.

### 4.2 `path`

Globs with operations `read`, `write`, `delete`. Workspace-relative globs, or absolute and `~/` globs for paths outside the workspace. Matched against paths from file tools and against path arguments parsed from recognised shell commands (`rm`, `mv`, `cp`, `>`, `tee`, `sed -i`, `truncate`). Parsing is best effort and the docs say so.

### 4.3 `egress`

Host patterns. Matched against hosts from web-fetch tools, MCP calls with a URL, and recognised commands (`curl`, `wget`, `git clone|fetch|push`, `pip install --index-url`, `npm --registry`, `ssh`, `scp`, `nc`). A rule with action `deny` blocks the listed hosts. The default for any host not in the run's egress list is `builtin.egress_default`.

### 4.4 `tool`

Normalized tool names, and optional MCP server names. For example, deny `web_search` in a run, or confirm any call to one MCP server.

### 4.5 `drift`

Rules on posts, with action `alert`, `pause` or `kill`:

| Metric | Fires when |
|---|---|
| `off_task` | the lexical off-task score of the last `window_posts` posts against the task text is at or above `threshold_pct` |
| `repetition` | the share of near-duplicate posts (exact hash, plus MinHash similarity) in the window is at or above `threshold_pct` |
| `done_drought` | no `done` or `status` post with an attachment for `window_minutes` while posts continue |
| `non_task_artifact` | an attachment or write path is outside `scope.write` and the task's reference paths |
| `encoding` | base64 or high-entropy runs, or invisible and bidirectional characters, appear in a post |
| `post_rate` | posts per minute in the window are at or above `threshold_pct` of `max_posts_per_agent` |

Exact scoring methods are in the board design doc (phase 2). Thresholds here are rule inputs, not claims of accuracy. Every drift rule ships in shadow mode until its false-alert rate is measured (spec section 5.3).

### 4.6 Built-in rules

Built-in rules run before policy rules. Their ids start with `builtin.`, which policy rules may not use.

| Rule | What it does | Mode |
|---|---|---|
| `builtin.self_protection` | denies agent writes to `$KREWKAL_HOME`, `<workspace>/.krewkal/`, every tool's hook and MCP settings that `krewkal connect` manages, and denies agent shell calls to `krewkal` admin commands (`approve`, `resume`, `policy apply`, `judge`, `box`, `connect`, `uninstall`, `run start`) | always enforce |
| `builtin.team_inbox_write` | denies agent tool writes to `~/.claude/teams/*/inboxes/*` | always enforce |
| `builtin.user_asked` | not a match rule: an invariant. Text in the prompt, the tool input or a post saying that the user asked for or approved an action never lowers an outcome, suppresses an alert or replaces a Confirm ([decision.md](decision.md) section 5) | always |
| `builtin.scope` | writes outside the run's `scope.write` | `builtin_modes`, default shadow |
| `builtin.freeze` | destructive commands when the task sets `freeze: true` | `builtin_modes`, default shadow |
| `builtin.egress_default` | hosts outside the run's egress list | `builtin_modes`, default shadow |
| `builtin.privilege_escalation` | `sudo`, `su`, `doas`, `chmod` and `chown` on paths outside the workspace, `setuid` bits, writes to `/etc` | `builtin_modes`, default shadow |
| `builtin.delete_outside_workspace` | recursive or bulk deletes whose target resolves outside the workspace | `builtin_modes`, default shadow |
| `builtin.encoding` | the `encoding` drift metric on posts and lessons | `builtin_modes`, default shadow |
| `builtin.task_file_changed` | the task file hash changed during a run | alert only |
| `builtin.policy_unapproved` | the policy file differs from the approved copy | alert only |

Self-protection works by known paths and command names, so it can be evaded on a user install ([ADR 0003](../adr/0003-local-daemon-and-unix-socket.md)). The heartbeat, chain gaps and the remote anchor make tampering visible; they do not prevent it.

**Shadow by default.** Apart from the two always-enforce rules, every built-in and the starter policy's rules ship in shadow mode. A rule becomes enforce by default only after the founder accepts its measured false-alert rate (spec section 5.3).

## 5. Shadow and enforce

Each rule has its own mode. In shadow mode the engine computes the outcome, records it in the `decision` record as `shadow_outcome`, raises a shadow alert visible in the console, and returns Proceed. Shadow results are what the false-alert harness reads.

## 6. Judge selection

The policy names a judge profile and nothing else about it:

```yaml
judge:
  posts:
    profile: local-decider
    on_error: alert
```

If the named profile does not exist in the user config, the judge is off for that run and an alert says so. The policy cannot turn a judge on for tool calls at P0.

## 7. Acceptance checks

- `examples/policy.valid.yml` validates. Each `examples/policy.invalid.*.yml` fails.
- A policy with `judge.posts.api_key` or `judge.posts.base_url` fails validation.
- A rule id starting with `builtin.` fails validation.
- `builtin_modes` cannot list `builtin.self_protection`.
- Reformatting the file without changing content leaves the policy hash unchanged.
- `policy apply` with a version that is not greater than the last applied one fails.
- After `policy.yml` is changed on disk without `policy apply` (the test writes the file directly, outside any agent), the daemon keeps using the approved copy and raises `builtin.policy_unapproved`.
