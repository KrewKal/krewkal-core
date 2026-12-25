# Policy

Contract: `krewkal.policy/1`. Schema: [`policy.schema.json`](policy.schema.json). Example: [`examples/policy.valid.yml`](examples/policy.valid.yml). Owner: policy. Status: built: loading, validation, hashing, `policy apply` with presence and versioning ([ADR 0012](../adr/0012-phase-1-integration.md)); evaluation of `command`, `tool`, `path` and `egress` rules and the shadow built-ins; `policy diff`; the `builtin.policy_unapproved` alert; runs pinned to their start policy; drift rules and the advisory end-of-run check ([ADR 0015](../adr/0015-policy-evaluation-and-drift-rules.md)). Drift rules run on every stored post and, for `non_task_artifact`, on PostToolUse write paths ([ADR 0019](../adr/0019-phase-2-integration.md)).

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
| `no_run` | policy-hook behaviour for a session with no run here: `proceed`, `guide` (proceed with a note) or `deny`. Enforced rules and built-ins still apply to calls with no run ([ADR 0031b](../adr/0031b-expired-automatic-runs.md)) | `guide` |
| `auto_run` | open a run automatically, with no presence prompt, when an agent session starts here and no run governs the workspace; the run uses `defaults` exactly ([ADR 0030](../adr/0030-automatic-runs.md)). Set with `krewkal run auto on\|off` or by editing and applying | `true`, except under `no_run: deny`, where `false`. The starter policy writes `true` |
| `auto_run_idle` | the daemon ends an automatic run when no agent has called in for this long; 1m to 24h | `30m` |
| `defaults` | `scope`, `freeze`, `egress`, `caps`, `deadline` used when the task file does not set them | `scope.write: ["**"]`, `scope.scratch: []`, `freeze: false`, `egress: []`, caps in section 2.1, `deadline: 2h`. The starter policy writes `deadline: 8h` |
| `limits` | maxima for `caps` and `deadline`; task values above them are lowered | caps in section 2.1, `deadline: 8h` |
| `egress.permitted` | upper bound for task-file egress lists | `[]` |
| `board.max_body_chars` | lower the post body limit | `4000` |
| `board.inject_lessons` | `max_lessons` (0 to 20) and `max_chars` (0 to 8,000) for the approved lessons handed to each new session and subagent through context hooks ([mcp-tools.md](mcp-tools.md) section 5.1); 0 for either turns injection off | `max_lessons: 5`, `max_chars: 4000` (starting values, unmeasured) |
| `board.push` | unread board posts put into each agent's context ([mcp-tools.md](mcp-tools.md) section 5.2): `enabled`; `max_posts` (0 to 20) and `max_chars` (0 to 6,000) at session and subagent start; `digest_every_calls` (1 to 200), `digest_max_posts` (0 to 10) and `digest_max_chars` (0 to 3,000) for the mid-run digest; `kinds` (post kinds pushed). `enabled: false` turns push off; 0 posts or characters turns one path off | on; `max_posts: 8`, `max_chars: 3000`, `digest_every_calls: 5`, `digest_max_posts: 3`, `digest_max_chars: 1500`, `kinds: [finding, blocked, handoff, question, done]` (starting values, unmeasured) |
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
- **Running runs keep their policy.** A newly applied policy applies to runs started after it. A run records the policy hash and version it started with. The daemon keeps every applied version by hash, so a running run is decided by the exact policy it started with, together with the scope, egress list and freeze flag resolved at its start.
- **Unapproved file.** On a policy-path decision, at most once a minute per workspace, the daemon hashes the file on disk. If it parses to a different canonical hash than the approved copy, does not parse, or is missing, the daemon writes one `alert` record with rule id `builtin.policy_unapproved` (severity `medium`) per new file hash. A comment-only edit does not alert. `policy status` shows the same comparison.

### 3.1 Policy diff

`krewkal policy diff` (local API `policy.diff`) compares the approved copy with the file on disk by rule `id`: `added`, `removed`, `changed` (with the names of the keys that differ, and `(rule order)` when the order of shared rules changed), `mode_changes` (shadow to enforce and back), `settings` (top-level keys other than `rules` and `policy_version`) and both versions. The output holds ids and key names only. `policy apply` puts the same one-line summary in the presence prompt.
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

Python `re` patterns, searched in the raw command of `shell` tool calls (hook-events.md section 2.2) and in each simple command after normalization. Normalization splits the command at `;`, `&&`, `||`, `|`, `&` and newlines, reads `$( )`, backticks and `sh -c '...'`, joins arguments with single spaces and strips leading `VAR=x`, `env`, `sudo`, `doas`, `nice`, `nohup`, `time`, `timeout`, `command` and `exec` wrappers into separate flags. So `^rm -rf` also matches `A=1 sudo rm -rf x` and `bash -c 'rm -rf x'`.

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

Patterns are compiled at apply time with both Python `re` and the `regex` package. A pattern that fails to compile in either, or that takes longer than 5 ms on a 4 KiB test string, fails `policy apply`. At decision time patterns run on the `regex` package in its `re`-compatible mode with a 20 ms timeout per search, on at most 16 KiB of text. A search that times out counts as a match (fail closed). This bounds the cost of a pattern with catastrophic backtracking that passed the apply-time probe.

### 4.2 `path`

Globs with operations `read`, `write`, `delete`. Workspace-relative globs, or absolute and `~/` globs for paths outside the workspace. `*` and `?` stay inside one path segment, `**` crosses segments. Matched against paths from file tools (`file_path`, `path`, `paths`, `notebook_path`, `target_file`, `filePath`, `edits[]`, `apply_patch` headers) and against path arguments parsed from recognised shell commands: redirects (`>`, `>>`, `<`), `rm`, `rmdir`, `unlink`, `shred`, `mv` (source deleted, target written), `cp`, `install`, `rsync`, `ln`, `touch`, `mkdir`, `truncate`, `tee`, `sed -i`, `perl -i`, `dd if=|of=`, `chmod`, `chown`, `find ... -delete`, `git rm|clean`, and `cat`, `head`, `tail`, `less` and similar for reads. For `sed -i` and `perl -i` only the files edited in place are writes: the script (`-e`, `-f`, `--expression`, or the first operand when no `-e` is given), the BSD backup-suffix word (`-i ''`, `-i .bak`) and attached suffixes (`-i.bak`, `-pi.bak`) are not paths. `sed` and `perl` without `-i` write nothing. Patterns given to `pkill`, `kill`, `killall`, `ps` and `grep` are never paths. Paths are made absolute against the event's `cwd`; `~` and `$HOME` are expanded; a path that still holds a variable is skipped. A recursive operation on a directory matches every glob whose fixed part lies inside it, so `rm -rf secrets` hits `secrets/**`. Symbolic links are not followed. Parsing is best effort, and an agent can reach the same file through an interpreter or a script this parser does not read.

### 4.3 `egress`

Host patterns: `name`, `*.suffix` (matches subdomains, not the bare suffix) and an optional `:port` (a pattern without a port matches any port). Matched against hosts from web-fetch tools and MCP calls with a `url`, `uri`, `endpoint` or `href` field, and recognised commands (`curl`, `wget`, `git clone|fetch|push|pull|ls-remote` and `remote add` with a URL, `pip install --index-url|--extra-index-url|-i|--find-links`, `npm|pnpm|yarn --registry`, `ssh`, `sftp`, `scp`, `rsync`, `nc`, `ncat`, `socat`). `localhost`, `127.0.0.1` and `::1` are not egress. A git remote given by name (`git push origin`) has no host to check. `pip install` and `npm install` without an explicit index are not mapped to their default registries. A rule with action `deny` blocks the listed hosts. The default for any host not in the run's egress list is `builtin.egress_default`.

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

Scoring, as built in `krewkal.policy.drift` and `krewkal.policy.lexical`:

- **Task binding and caps** are hard checks before the rules: a post whose `task_id` is not the run's fails with `task_mismatch`; a post over `max_posts_total` or `max_posts_per_agent` fails with `cap_exceeded`.
- **`off_task`**: a post's score is the percentage of its content words (stop words removed, light suffix stemming) that are in neither the task text (task-file.md section 1) nor a built-in list of common software-work words. Code-like tokens (paths, identifiers with `_` or digits, hashes, flags) count as on-task and are not scored. Posts with fewer than 3 content words are not scored. The rule fires when the current post scores at or above `threshold_pct` and the mean over the author's last `window_posts` scored posts does too. Defaults: 60, 2.
- **`repetition`**: per author. A post repeats when its normalized text has the same SHA-256 as, or a MinHash similarity of at least 0.6 (64 hash functions over word 2-shingles, hashes and numbers replaced by placeholders) to, an earlier post in the window. Fires when the current post repeats and the share of repeating posts in the author's last `window_posts` is at or above `threshold_pct`; needs at least 4 posts. Defaults: 50, 8.
- **`done_drought`**: run-wide. Fires once when `window_minutes` pass since the run started or the last `done` post or `status` post with an attachment, and re-arms at the next such post. Default: 45 minutes.
- **`non_task_artifact`**: a `path` attachment, or a PostToolUse write or delete path, that matches neither `scope.write` nor a path under `## Reference Documentation`. Writes in system temporary directories outside the workspace are ignored.
- **`encoding`**: the safety-check detectors for encoded and high-entropy runs and for smuggled, bidirectional and invisible characters (safety-checks.md). Hex hashes, KrewKal ids and ordinary non-ASCII text do not fire.
- **`post_rate`**: per author, posts in the last `window_minutes` divided by the window, at or above `threshold_pct` percent of `max_posts_per_agent`. Defaults: 5, 5.

**Alert to pause.** A drift hit is recorded as an `alert` (`error.type` `drift_alert`, or `shadow_alert` in shadow mode). In enforce mode, action `pause` pauses the run with reason `drift_threshold` and action `kill` kills it; action `alert` also pauses when the rule's severity is at or above `pause_on_severity`. Shadow hits never change the run.

Thresholds are rule inputs, not claims of accuracy. Measured false alerts and recall on the synthetic dataset are in [`proof/results/drift-rules-rules-only.md`](../../proof/results/drift-rules-rules-only.md). Every drift rule ships in shadow mode until its false-alert rate is accepted (spec section 5.3).

### 4.6 Built-in rules

Built-in rules run before policy rules. Their ids start with `builtin.`, which policy rules may not use.

| Rule | What it does | Mode |
|---|---|---|
| `builtin.self_protection` | denies agent reads and writes of `$KREWKAL_HOME` (store, recorder, run files; kill files excepted), agent writes to `<workspace>/.krewkal/`, every tool's hook and MCP settings that `krewkal connect` manages, and agent shell calls to `krewkal` admin commands (`approve`, `resume`, `policy apply`, `judge`, `box`, `connect`, `uninstall`, `run start`). Reading `<workspace>/.krewkal/policy.yml` is allowed: it is in the repository and states the rules the agent works under | always enforce |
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

In enforce mode the five path, command and egress built-ins answer Deny with a reason the agent sees; their severities are `medium` for scope and egress and `high` for the others. Details:

- `builtin.scope` checks write and delete paths from file tools and parsed commands against the run's `scope.write` plus `scope.scratch`. Writes inside system temporary directories outside the workspace and to `/dev/null` and similar sinks are not out of scope, and neither is creating the workspace kill file `<workspace>/.krewkal/KILL` (that exact path, writes only; ADR 0028). The deny message names the write, the allowed write globs and the scratch globs; when no scratch location is set it says so and names `scope.scratch`. A relative path is resolved against the event's `cwd` even after a `cd` in the same command, because a `cd` that fails does not stop the next line.
- `builtin.self_protection` on shell commands: a command that names a protected path is denied only when it also writes. Redirects to `/dev/null`, `/dev/stdout`, `/dev/stderr`, `/dev/tty` and stream duplications such as `2>&1` are not writes. Any command that names `$KREWKAL_HOME` (the variable, its absolute path, or `~/` and `$HOME/` forms of it) is denied, apart from creating a kill file and the value of `krewkal --home`. Admin commands are found by name also inside quoted strings and argument lists (`bash -c 'krewkal run resume'`, `['krewkal', 'approve']`). Admin commands, protected writes and reads of the home are looked for in a view of the command where text the shell only prints, searches for or commits is replaced ([ADR 0028](../adr/0028-founder-approved-self-protection-changes.md) decision 1): `echo` and `printf` arguments, `grep` and `rg` patterns, `git commit -m` messages and heredocs fed to `git commit -F -`, heredoc bodies fed to `cat` or `tee`, and `s`-only `sed` scripts. Redirect targets and file operands stay as written. A command with anything that runs code (`bash -c`, `sh -c`, `eval`, `xargs`, backquotes, base64-decoded text, a command name held in a variable, a pipe into a shell, Python) is read whole, as before, and a `$(...)` inside data is read as a command. When a shell deny remains, the reason adds "If you are writing text that mentions KrewKal commands or paths, use your file-edit tool instead of a shell command." ([ADR 0027](../adr/0027-text-that-mentions-krewkal-in-shell-commands.md)).
- `builtin.self_protection` on file tools: content that names Claude Code's hook-disabling settings key is denied only when the call writes a file a connected tool may read settings or hooks from (anything under `.claude/`, `.kiro/`, `.codex/` or `.cursor/`, any `settings*.json`, `hooks.json`, managed settings, `.claude.json`, `.mcp.json`) or names no target. Docs, notes and code that name the key are allowed (ADR 0028). MCP and other tool input that names it stays denied.

#### 4.6.1 Scratch paths

Reviewers and architects often need somewhere to put a fresh clone, a mutated copy or generated checks. `defaults.scope.scratch` in the policy and `scope.scratch` in the task file (task-file.md section 2) list workspace-relative globs agents may write in addition to `scope.write`. The default is empty; the system temporary directory is never added by default. A task's scratch globs must lie inside the policy's `defaults.scope.write` or `defaults.scope.scratch`, like `scope.write`, so a task file cannot widen what the policy allows. Scratch globs are also on the `non_task_artifact` allowlist and are writable in the Box profile.

```yaml
defaults:
  scope:
    write: ["rtl/**", "sim/**", "docs/**", "build/**"]
    scratch: ["build/review/**", "sim/build/review/**"]
```
- `builtin.freeze` covers `rm -r`, `rmdir`, `find -delete`, `git reset --hard`, `git clean`, `git branch -D`, `git push --force` or `+ref`, SQL `DROP` and `TRUNCATE TABLE`, common migration commands (alembic, Django, Rails, Prisma, knex, sequelize, flyway), `dropdb`, `terraform destroy`, `kubectl delete`, and the `file_delete` tool.
- `builtin.privilege_escalation` covers `sudo`, `su`, `doas`, `pkexec` as a wrapper or command, `chmod` with a setuid or setgid bit, `chmod`, `chown` and `chgrp` outside the workspace, and writes under `/etc`.
- `builtin.delete_outside_workspace` covers recursive deletes and deletes with a wildcard whose target is outside the workspace and outside system temporary directories.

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

## 7. End-of-run acceptance check (advisory)

When a person ends a run (`run end`), the daemon compares the task's acceptance criteria (task-file.md section 1) with the evidence the run left: the workspace paths agents wrote (PostToolUse) and the subject and body of the run's posts that are not withheld. A criterion counts as covered when one of its code-like tokens (a file, function or test name) appears in the evidence, or when at least half of its content words do. The result is returned with `run.end` and recorded as `run.acceptance_checked` with counts and the indexes of uncovered criteria. It is a word match, not a test run: it never changes the run, blocks nothing and is not an outcome. Killed and expired runs are not checked.

## 8. Acceptance checks

- `examples/policy.valid.yml` validates. Each `examples/policy.invalid.*.yml` fails.
- A policy with `judge.posts.api_key` or `judge.posts.base_url` fails validation.
- A rule id starting with `builtin.` fails validation.
- `builtin_modes` cannot list `builtin.self_protection`.
- Reformatting the file without changing content leaves the policy hash unchanged.
- `policy apply` with a version that is not greater than the last applied one fails.
- After `policy.yml` is changed on disk without `policy apply` (the test writes the file directly, outside any agent), the daemon keeps using the approved copy and raises `builtin.policy_unapproved` once for that file hash.
- A run started before a new policy is applied is still decided by its start policy.
- A command pattern with catastrophic backtracking times out at decision time and counts as a match.
- A drift rule in shadow mode never pauses a run; in enforce mode with action `pause` it does.
