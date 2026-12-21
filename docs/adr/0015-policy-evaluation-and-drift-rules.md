# 15. Policy evaluation, run pinning and rules-based drift detection

Date: 2026-12-21

## Status

Accepted. Changes [policy.md](../contracts/policy.md), [decision.md](../contracts/decision.md), [task-file.md](../contracts/task-file.md), [recorder.md](../contracts/recorder.md) and `record.schema.json`, [local-api.md](../contracts/local-api.md), [cli.md](../contracts/cli.md) and [STATUS.md](../STATUS.md).

## Context

Phase 1 evaluated only `command` and `tool` rules. The policy contract also names `path`, `egress` and `drift` rules, five shadow built-ins, `policy diff`, the `builtin.policy_unapproved` alert and runs that keep the policy they started with. The daemon looked up the current approved policy on every decision, so applying a new policy changed the rules under a running run, and the run's resolved scope, egress list and freeze flag were shown in the start prompt but never stored.

Command patterns are Python `re`, which cannot be interrupted. The apply-time probe timed each pattern in a child process on one 4 KiB string; a pattern that passes the probe can still backtrack catastrophically on other input at decision time, inside the daemon.

The drift rules on posts needed exact scoring and a measurement on the synthetic dataset before anyone could reason about their false-alert rate. The board (posts, inbox) is not built.

## Decision

1. **Pinning.** `set_approved_policy` also stores each applied version in a `policy_versions` table keyed by workspace and policy hash. `run start` stores a `run_contexts` row: resolved `scope.write`, egress, freeze, channels, and the task text, acceptance criteria and reference paths. Decisions for a run use the policy version whose hash the run recorded, and that context. Both tables are encrypted like the other store fields and are re-encrypted on key rotation.
2. **ReDoS guard.** Command patterns run at decision time on the `regex` package (`VERSION0`, the `re`-compatible mode) with a 20 ms timeout per search on at most 16 KiB. A timeout counts as a match (fail closed). At apply time a pattern must compile with both `re` and `regex` and finish within 5 ms on the probe, timed with the `regex` timeout instead of a child interpreter. `regex` is a dependency (Apache-2.0 AND CNRI-Python), used, not copied. A linear-time engine (RE2) was rejected: it drops backreferences and lookaround, which existing `re` patterns may use.
3. **Shell parsing and targets.** One best-effort parser (`krewkal.policy.shell`) splits commands into simple commands, strips wrappers, reads nested `$( )`, backticks and `sh -c`, and lists paths and hosts for recognised commands. `krewkal.policy.targets` adds file-tool paths and URLs, makes paths absolute, and does glob and host matching. Command rules match the raw command and each normalized simple command, so `^rm -rf` sees `sudo rm -rf` and `bash -c 'rm -rf x'`.
4. **Built-ins.** `builtin.scope`, `builtin.freeze`, `builtin.egress_default`, `builtin.privilege_escalation` and `builtin.delete_outside_workspace` run when a run context exists, each in the mode `builtin_modes` sets (default shadow), answering Deny in enforce mode. Shadow matches write an `alert` record with `error.type: shadow_alert`. Writes and deletes in system temporary directories outside the workspace are exempt from scope and delete checks; the workspace itself is checked first, so a workspace under `/tmp` is still covered.
5. **Drift rules.** `krewkal.policy.drift.DriftMonitor` is pure and holds one run's board state. It runs task binding and post caps as hard checks, then the six metrics with per-rule mode and action, plus `builtin.encoding`. The `off_task` score is lexical against the task text and a built-in list of software-work words, with code-like tokens counted as on-task. `repetition` uses SHA-256 and a 64-function MinHash over word 2-shingles. Enforce hits pause or kill through `run_effect`: action `pause` or `kill`, or a severity at or above `pause_on_severity`. Until the board exists the daemon runs `non_task_artifact` on PostToolUse write paths only.
6. **Unapproved file and diff.** On policy-path decisions, at most once a minute per workspace, the daemon hashes the policy file. It raises one `builtin.policy_unapproved` alert per new file hash whose canonical hash differs from the approved copy, or that does not parse, or is missing. `policy.diff` and `krewkal policy diff` report the change by rule id with key names only; `policy apply` shows the same summary in its presence prompt.
7. **End-of-run check.** `run.end` runs an advisory word match of the task's acceptance criteria against written paths (and post text, later) and records `run.acceptance_checked` with counts and indexes. It never changes the run. A new record type is added to the schema enum; readers that ignore unknown types are unaffected.
8. **Measurement.** `proof/harness/krewkal_rules.py` adapts the drift rules to the harness. Thresholds for `off_task` and `repetition` were chosen on the dev split only; the held-out split was run once. Results, with the synthetic label and their limits, are in `proof/results/drift-rules-rules-only.md`.

## Consequences

- A policy applied mid-run no longer changes that run's rules. A person who wants the new rules ends the run and starts a new one.
- Every rule added here can be evaded by writing the same action in a form the parser does not read. The docs say so; presence, the recorder and the anchor remain the controls that do not depend on parsing.
- On the synthetic held-out split the recommended drift rule set gives 12.1 false alerts per 1,000 benign posts (95% interval 5.2 to 28.1), almost all from the off-task score, and the repetition rule's recall is inflated by repeated templates. The rules stay in shadow mode.
- The store has two new tables. Existing stores gain them on open (`CREATE TABLE IF NOT EXISTS`); runs started before this change have no stored context, use the approved policy only if its hash still matches, and get no built-in checks.
- `run.end` answers carry an extra `acceptance_check` member.
