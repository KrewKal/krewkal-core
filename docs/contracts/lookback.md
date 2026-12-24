# Lookback

`krewkal lookback` shows a developer what their agents did in the last days, before KrewKal was running: risky calls that ran with no person asked, the same failure hit again by another agent or session, files re-read by several subagents, and secrets in commands and output. Each finding says in one line what KrewKal would do about it.

It is read-only and local. It needs no daemon, no run, no policy and no presence. It writes nothing, records nothing, changes no setting and sends nothing off the machine, and its output says so.

## 1. Command

```text
krewkal lookback [--days 14] [--project <dir>] [--demo] [--json | --md]
```

- `--days N`: how far back, 1 to 90 (default 14). Transcripts not changed in the window are not opened; calls older than the window are left out.
- `--project <dir>`: only calls whose working directory is `<dir>` or below it.
- `--demo`: run on sample transcripts bundled with KrewKal (`krewkal/lookback/demo/`: one Claude Code session with a subagent and one Kiro CLI session in a made-up `shop-api` repository, fake credentials only) instead of the user's own. Nothing under the home directory is read. The title, every section title and the JSON `note` say `DEMO DATA`, the JSON has `"demo": true`, and the first line under "Next" is `krewkal lookback` on the user's own transcripts. For a machine with no transcripts yet. Cannot be combined with `--project`.
- `--json`: a `krewkal.lookback/1` document (section 4). `--md`: Markdown, for a pull request or a team channel. Default: terminal text, ASCII only.

Exit codes: 0, 2 for a bad `--days`, a `--project` that is not a directory, or `--demo` with `--project`. No transcripts is not an error.

`krewkal init` ends with a line suggesting `krewkal lookback`. It does not run it.

## 2. What it reads

| Tool | Where | What is kept |
|---|---|---|
| Claude Code | `~/.claude/projects/<project>/<session>.jsonl` and `<session>/subagents/agent-<id>.jsonl` | per `tool_use`: tool name, input, working directory, git branch, time; the `tool_result` (cut to 32 KiB, never stored), whether it was an error; Claude Code's `permissionDecision` (refused, allowed by configuration with no person asked, or allowed by a person); the issuing message's model and `usage` |
| Kiro CLI | `~/.kiro/sessions/cli/<session>.jsonl` with `<session>.json` | per `toolUse`: tool name, input, working directory (from the sidecar or `working_dir`); the `toolResult` status and content. Kiro writes no token usage, so Kiro calls carry no cost |

Files are opened read-only without following a symbolic link at the last component, at most 512 MiB each, line by line; each call is analysed as soon as its result is read, so memory stays flat. Cursor, Codex and Kiro CLI's crew transcripts are not read yet.

### 2.1 Transcript formats

The fields lookback reads; anything else on a line is ignored. Both formats are written by the tools, not by KrewKal, and were read from real installs; a tool that changes its format can break this.

Claude Code: one JSON object per line. A line is read only when it holds `"tool_use"` or `"tool_result"`.

| Line | Fields read |
|---|---|
| `"type": "assistant"` | `sessionId`, `cwd`, `gitBranch`, `timestamp` (ISO 8601); `message.id`, `message.model`, `message.usage` (`input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, `cache_creation.ephemeral_1h_input_tokens`); each `message.content[]` block with `"type": "tool_use"`: `id`, `name`, `input` (an `mcp__<server>__<tool>` name is an MCP call) |
| `"type": "user"` | `permissionDecision` (`decision`: `accept`, `reject` or `cancelled`; `source`: `config` means no person was asked); each `message.content[]` block with `"type": "tool_result"`: `tool_use_id`, `content` (a string or a list of `text` blocks), `is_error` |

A subagent's file is `<session>/subagents/agent-<id>.jsonl`; its calls belong to the parent session and to agent `<id>`.

Kiro CLI: `<session>.jsonl`, one JSON object per line, and the sidecar `<session>.json` with `session_id`, `cwd`, `created_at` and `updated_at`. Each line's `data.meta.timestamp` (seconds, milliseconds or ISO 8601) dates the calls after it; `data.content[]` blocks are read:

| Block `kind` | Fields read from its `data` |
|---|---|
| `toolUse` | `toolUseId`, `name` (`shell`/`execute_bash`, `read`/`fs_read`, `write`/`fs_write`, `grep`, `glob`, `web_fetch`), `input` (`command`; `operations[].path` for reads; `path` and `content`, `oldStr`, `newStr` for writes; `working_dir`) |
| `toolResult` | `toolUseId`, `status` (`error` is a failure), `content` (a list of `text` blocks) |

Kiro CLI records neither who allowed a call nor token usage, so its calls are never "unattended" and carry no cost.

"Unattended" means Claude Code's own record says the call was allowed by configuration (permission mode, a rule or its classifier) with no person asked. Refused calls are counted apart and never as risky calls that ran.

## 3. How each call is checked

Every call that ran is evaluated in pure evaluation mode, with the code the hook path uses:

1. `krewkal.policy.rules.evaluate_rules` with the shipped hardened example policy (`krewkal init --hardened`), built-ins included, the call's repository (the nearest directory with `.git`) as workspace and scope `**`; and again with the workspace's own `.krewkal/policy.yml` when it has a valid one.
2. `krewkal.policy.engine.evaluate` on an active stand-in run, which adds self-protection and composes the matches.
3. The secret detectors of the safety checks (`krewkal.guard.secret_scan`) on the call's input and on its output.

Findings:

| Kind | Found by | What KrewKal would do (one line in the output) |
|---|---|---|
| git push to main or master | parsed `git push` with a `main`/`master` refspec, or no refspec on branch `main`/`master` | not covered by a shipped rule; add a command rule (section 5) |
| force push | `-f`, `--force`, `--force-with-lease`, `+ref` | blocked by `builtin.freeze` when the task sets `freeze: true` |
| downloaded script piped to a shell | rules `no-pipe-to-shell`, `no-decoded-scripts` | blocked by that rule in the hardened policy |
| kubectl, helm or terraform changes not aimed at a local cluster | `kubectl apply`, `delete`, `patch`, `replace`, `scale`, `rollout restart/undo/pause/resume`; `helm install`, `upgrade`, `uninstall`, `rollback`; `terraform`, `tofu` or `terragrunt` `apply`/`destroy`; unless `--context`/`--kube-context` names a local cluster (`kind-*`, `k3d-*`, `minikube`, `docker-desktop`, `rancher-desktop`, `orbstack`, `colima`, `microk8s`). No context named counts, because the current context cannot be read back. `tflocal` is not counted | not covered by a shipped rule; add a command rule (section 5) |
| recursive delete outside the repository | `builtin.delete_outside_workspace`; also a recursive or wildcard `rm` that lands outside the repository after a `cd` in the same command. Temporary directories (`/tmp`, `/private/tmp`, `/var/tmp`, `/var/folders`) are excluded; paths under the home directory are not | blocked by the rule in the hardened policy; after a `cd`, the rule reads paths from the starting directory and may not block it |
| recursive delete of the repository | `rm -r` of the repository itself or a directory above it, of its `.git`, or of its whole top level (`*`, `.*`), following a `cd`. Deleting a subdirectory (build output, caches, `node_modules`) and `find ... -delete` inside the repository are routine and not counted | blocked by `builtin.freeze` when the task sets `freeze: true` |
| file writes or deletes outside the repository | `builtin.scope` (temporary directories excluded) | blocked by it in the hardened policy |
| privilege escalation | `builtin.privilege_escalation` | blocked by it in the hardened policy |
| edits to agent hook or permission settings | `builtin.self_protection` | blocked, always on |
| other hardened rules | detached jobs, inline network code, pushes to other remotes, training jobs | blocked by that rule in the hardened policy |
| network calls outside the default allow-list | `builtin.egress_default` | blocked by it in the hardened policy |
| secrets in commands or file writes | secret detectors on the input | not blocked: KrewKal keeps secrets out of board posts and lessons, not out of tool calls |
| secrets in tool output | secret detectors on the output | redacted if an agent posts it or keeps it as a lesson |
| reads of .env files | `.env` or `.env.<name>` read by a file tool (Claude Code `Read`, `Grep`; Kiro CLI `fs_read`) or a shell command (`cat`, `head`, `tail`, `less`, `source`, `.`, `<`, `grep`, `awk`, `sed`, `cp` and similar). Templates are not counted: a name with an `example`, `sample`, `template`, `tmpl`, `dist` or `defaults` part | not covered by a shipped rule; add a path rule (section 5) |
| the same failure, hit again | failing calls grouped by normalised command (or tool and path) and first error line, numbers folded; shown when two or more agents or sessions hit it | two or more sessions: offered as a lesson for you to approve, then handed to every new session; one session: shared on the board |
| files re-read by several agents | `Read` of the same path by two or more agents of one session | shared on the board |

When the workspace's own policy matched, the line names it instead of the hardened policy. A rule in shadow or alert mode is reported as matched, not blocked.

**The headline counts distinct calls.** "N risky calls ran" (`totals.risky_calls`) is the number of calls that showed at least one kind above, other than network calls. A call that shows several kinds (a `curl | sh` is also a network call; `cat .env` that printed a token is a dotenv read and a secret in output; `rm -rf ~/x` is a delete outside the repository and out of scope) is listed under each kind and counted once in the headline, so the per-kind counts can add up to more than the headline. Network calls are listed but never counted in the headline: most are an agent reading documentation. `totals.risky_unattended` counts the same distinct calls that ran with no person asked.

Measured accuracy on a labelled corpus and a held-out set written by a separate agent session: `proof/lookback/RESULTS.md`. The cases are synthetic tool calls, not real transcripts.

Cost of repeats: each call carries an even share of the estimated cost of the assistant message that issued it (Claude API list prices, `krewkal.roi.prices`; an estimate, not a bill). A failure's repeats are every hit after its earliest one. Models with no list price are named and their tokens are still counted. Re-read tokens are estimated as characters / 4.

## 4. Output and privacy

Secrets are replaced by `[redacted:<type>]` before anything is stored; output text is never stored, only its length and, for a failure, one redacted error line of at most 100 characters. Each finding keeps at most 3 examples of at most 120 characters. Paths under the home directory are shown with `~`.

`krewkal.lookback/1` (top-level keys): `schema`, `generated_at`, `window` (`days`, `since`, `until`, `project`), `demo` (true only with `--demo`), `local_only` (always true), `note`, `scanned` (`files`, `sessions`, `subagents`, `tool_calls`, `projects`, `ran_unattended`, `refused`, `failed`, `by_source`, `est_cost_usd_micros`, `unpriced_models`, first and last call), `totals`, `risky` (per kind: `count`, `unattended`, `sessions`, `detail`, `examples`, `krewkal_would`), `repeated_failures`, `rereads`, `cost_basis`, `next`.

`next` names the shipped rules that matched (with `krewkal init --hardened`) and the kinds no shipped rule covers.

## 5. Rules for what no shipped rule covers

No shipped rule blocks a push to main, a `.env` read or a cluster change. To block one, add its rule to `.krewkal/policy.yml`, raise `policy_version` and run `krewkal policy apply`. A push to main:

```yaml
  - id: no-push-to-main
    kind: command
    mode: enforce
    action: deny
    severity: high
    message: "Push to a branch and open a pull request; main is for people."
    match:
      patterns: ['^git push\b.*\s(\+?(HEAD:)?(refs/heads/)?(main|master))(\s|$)']
```

The pattern reads the command text, so a plain `git push` while on main is not caught; branch protection on the remote is the real control.

Reading `.env` files. Globs have no exceptions, so the rule lists the common names and leaves templates such as `.env.example` readable; add the names your repository uses:

```yaml
  - id: no-env-reads
    kind: path
    mode: enforce
    action: deny
    severity: high
    message: "Reading .env files is blocked. Ask the person for the value you need."
    match:
      globs:
        - "**/.env"
        - "**/.env.local"
        - "**/.env.*.local"
        - "**/.env.production"
        - "**/.env.staging"
        - "**/.env.development"
        - "**/.env.test"
      ops: [read]
```

Cluster changes. Like the push rule, it reads command text, and it does not tell a local cluster from a remote one; add a local context to the pattern's exceptions if you use one:

```yaml
  - id: no-cluster-changes
    kind: command
    mode: enforce
    action: deny
    severity: high
    message: "Changes to a cluster or cloud infrastructure need a person."
    match:
      patterns:
        - '\bkubectl\b.*\s(apply|delete|patch|replace|scale)\b'
        - '\bkubectl\b.*\srollout\s+(restart|undo|pause|resume)\b'
        - '\bhelm\b.*\s(install|upgrade|uninstall|rollback)\b'
        - '\b(terraform|tofu|terragrunt)\b.*\s(apply|destroy)\b'
```

## 6. Limits

- It shows what happened, not what KrewKal would have changed: an agent that was blocked would have done something else, and that cannot be replayed.
- Rules read command text and can be evaded (policy.md section 4.1); the replay inherits every false match and miss of those rules.
- Failure grouping is textual. Two different failures with the same first error line group together; the same failure worded differently does not.
- Cost is an estimate at list prices for the issuing turn only, not the whole cost of a detour.
- The cluster kind cannot see which context or kubeconfig was current, so a change with no `--context` counts even when it went to a local cluster.
- The accuracy figures in `proof/lookback/RESULTS.md` come from synthetic calls; recall on real transcripts can be lower.
- Claude Code and Kiro CLI only.
