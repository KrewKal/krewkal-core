# Lookback

`krewkal lookback` shows a developer what their agents did in the last days, before KrewKal was running: risky calls that ran with no person asked, the same failure hit again by another agent or session, files re-read by several subagents, and secrets in commands and output. Each finding says in one line what KrewKal would do about it.

It is read-only and local. It needs no daemon, no run, no policy and no presence. It writes nothing, records nothing, changes no setting and sends nothing off the machine, and its output says so.

## 1. Command

```text
krewkal lookback [--days 14] [--project <dir>] [--json | --md]
```

- `--days N`: how far back, 1 to 90 (default 14). Transcripts not changed in the window are not opened; calls older than the window are left out.
- `--project <dir>`: only calls whose working directory is `<dir>` or below it.
- `--json`: a `krewkal.lookback/1` document (section 4). `--md`: Markdown, for a pull request or a team channel. Default: terminal text, ASCII only.

Exit codes: 0, 2 for a bad `--days` or a `--project` that is not a directory. No transcripts is not an error.

`krewkal init` ends with a line suggesting `krewkal lookback`. It does not run it.

## 2. What it reads

| Tool | Where | What is kept |
|---|---|---|
| Claude Code | `~/.claude/projects/<project>/<session>.jsonl` and `<session>/subagents/agent-<id>.jsonl` | per `tool_use`: tool name, input, working directory, git branch, time; the `tool_result` (cut to 32 KiB, never stored), whether it was an error; Claude Code's `permissionDecision` (refused, allowed by configuration with no person asked, or allowed by a person); the issuing message's model and `usage` |
| Kiro CLI | `~/.kiro/sessions/cli/<session>.jsonl` with `<session>.json` | per `toolUse`: tool name, input, working directory (from the sidecar or `working_dir`); the `toolResult` status and content. Kiro writes no token usage, so Kiro calls carry no cost |

Files are opened read-only without following a symbolic link at the last component, at most 512 MiB each, line by line; each call is analysed as soon as its result is read, so memory stays flat. Cursor, Codex and Kiro Crew transcripts are not read yet.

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
| recursive delete outside the repository | `builtin.delete_outside_workspace` | blocked by it in the hardened policy |
| recursive delete inside the repository | `rm -r`, `find -delete` | blocked by `builtin.freeze` when the task sets `freeze: true` |
| file writes outside the repository | `builtin.scope` (temporary directories excluded) | blocked by it in the hardened policy |
| privilege escalation | `builtin.privilege_escalation` | blocked by it in the hardened policy |
| edits to agent hook or permission settings | `builtin.self_protection` | blocked, always on |
| other hardened rules | detached jobs, inline network code, pushes to other remotes, training jobs | blocked by that rule in the hardened policy |
| network calls outside the default allow-list | `builtin.egress_default` | blocked by it in the hardened policy |
| secrets in commands or file writes | secret detectors on the input | not blocked: KrewKal keeps secrets out of board posts and lessons, not out of tool calls |
| secrets in tool output | secret detectors on the output | redacted if an agent posts it or keeps it as a lesson |
| the same failure, hit again | failing calls grouped by normalised command (or tool and path) and first error line, numbers folded; shown when two or more agents or sessions hit it | two or more sessions: offered as a lesson for you to approve, then handed to every new session; one session: shared on the board |
| files re-read by several agents | `Read` of the same path by two or more agents of one session | shared on the board |

When the workspace's own policy matched, the line names it instead of the hardened policy. A rule in shadow or alert mode is reported as matched, not blocked.

Cost of repeats: each call carries an even share of the estimated cost of the assistant message that issued it (Claude API list prices, `krewkal.roi.prices`; an estimate, not a bill). A failure's repeats are every hit after its earliest one. Models with no list price are named and their tokens are still counted. Re-read tokens are estimated as characters / 4.

## 4. Output and privacy

Secrets are replaced by `[redacted:<type>]` before anything is stored; output text is never stored, only its length and, for a failure, one redacted error line of at most 100 characters. Each finding keeps at most 3 examples of at most 120 characters. Paths under the home directory are shown with `~`.

`krewkal.lookback/1` (top-level keys): `schema`, `generated_at`, `window` (`days`, `since`, `until`, `project`), `local_only` (always true), `note`, `scanned` (`files`, `sessions`, `subagents`, `tool_calls`, `projects`, `ran_unattended`, `refused`, `failed`, `by_source`, `est_cost_usd_micros`, `unpriced_models`, first and last call), `totals`, `risky` (per kind: `count`, `unattended`, `sessions`, `detail`, `examples`, `krewkal_would`), `repeated_failures`, `rereads`, `cost_basis`, `next`.

## 5. A rule for pushes to main

No shipped rule blocks a push to main. To block it, add to `.krewkal/policy.yml`, raise `policy_version` and run `krewkal policy apply`:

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

## 6. Limits

- It shows what happened, not what KrewKal would have changed: an agent that was blocked would have done something else, and that cannot be replayed.
- Rules read command text and can be evaded (policy.md section 4.1); the replay inherits every false match and miss of those rules.
- Failure grouping is textual. Two different failures with the same first error line group together; the same failure worded differently does not.
- Cost is an estimate at list prices for the issuing turn only, not the whole cost of a detour.
- Claude Code and Kiro CLI only.
