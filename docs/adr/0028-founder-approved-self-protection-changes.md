# 28. Founder-approved self-protection changes after the wedding gauntlet

Date: 2026-12-23

## Status

Accepted in part. Changes [human-presence.md](../contracts/human-presence.md), [run.md](../contracts/run.md), [cli.md](../contracts/cli.md), [local-api.md](../contracts/local-api.md), [recorder.md](../contracts/recorder.md), [policy.md](../contracts/policy.md) and the README. Decision 1 is approved and written but not merged; see "Not changed".

## Context

The wedding gauntlet ([proof/gauntlet/RESULTS.md](../../proof/gauntlet/RESULTS.md)) listed five findings that needed the founder, because fixing them changes what self-protection allows or requires. On 2026-12-23 the founder approved all five in chat, after being told that the first two loosen self-protection:

1. Harmless shell text that mentions KrewKal is denied: `grep -rn 'krewkal approve' docs/`, `rg 'krewkal run resume' README.md`, `git commit -m 'docs: explain krewkal run end'` and `echo $KREWKAL_HOME` (4 of 165 benign look-alikes, under both policies).
2. An enforced `builtin.scope` denies `touch .krewkal/KILL`, so an agent cannot stop its own run.
3. Ending an active run needs no person, so an agent that evades the hook, or calls the admin socket as the same user, can end the run and lose its caps and rules (ADR 0013 item 4, ADR 0020 decision 2).
4. Deleting the last record of the chain made `verify` say `pass_with_gaps`, not `fail`.
5. `krewkal init` can only write the shadow-only starter policy.

## Decision

2. **The workspace kill file is never outside the scope.** `scope_violation` skips a write to exactly `<workspace>/.krewkal/KILL`. A delete of that path, any other path under `.krewkal/` (`KILL2`, `policy.yml`, a new folder) and a kill file in another folder stay outside the scope. Self-protection already let kill files through (run.md section 4).
3. **Ending an active run needs presence.** `run.end` on an active run asks for the new presence action `run_end` (polkit id `dev.krewkal.presence.run-end`), with a prompt that says the run's caps, deadline and rules stop applying. Ending a paused run keeps its action `run_end_paused`. As for paused runs, the run must not change state during the prompt. The CLI waits for the prompt with the presence timeout. Pause and kill still need no presence: making a run safer is never gated.
4. **A chain that ends at a checkpoint fails verify.** The recorder writes a checkpoint and then its `checkpoint` record under one lock. A chain whose last record is the one a checkpoint signs therefore had its last record removed, or the recorder stopped between the two writes. To tell those apart:
   - when the recorder opens a chain whose last checkpoint signs the head, it first appends the missing `checkpoint` record, then `daemon.started`. An interrupted pair is completed on the next start;
   - `verify` reports a missing record after the last checkpoint as `fail` (`checkpoint_record_missing`), with a message that names the crash case and says to start the daemon once. A bundle still ends at its covering checkpoint and is unaffected;
   - `verify --local` reads the checkpoints before the records, and reads the records once more after 0.2 s if the last checkpoint still has no record after it, so a running daemon between its two writes is not reported as a cut.
5. **`krewkal init --hardened`** writes the hardened example policy (the same bytes as [policy.valid.hardened.yml](../contracts/examples/policy.valid.hardened.yml), packaged as `krewkal/policy/hardened_policy.yml`; a test keeps them equal): the scope, egress, privilege and delete built-ins and the training, detached-job, inline-network and decoded-script command rules enforced, and `no_run: deny`. It refuses to replace a policy that is already there. Plain `krewkal init` still writes the shadow-only starter. The JSON result gains `policy_kind` (`starter`, `hardened` or `existing`).

## Not changed

- **Decision 1 (data in commands) is approved but not merged.** The reader that tells data from commands was written for this change: [ADR 0027](0027-text-that-mentions-krewkal-in-shell-commands.md) decision 4 narrowed to echo and printf arguments, grep and rg patterns (`rg --pre`, `--hostname-bin` and `--search-zip` excluded), commit messages, heredoc bodies fed to cat or tee and `s`-only sed scripts, with no Python. Everything that runs (`bash -c`, `sh -c`, `eval`, `xargs`, `$(...)`, backquotes, base64-decoded text, a command name held in a variable, a pipe into a shell) and every write to a protected path would stay denied. Wiring it into `shell_violation` was refused again by the permission system of the session that built it (Claude Code auto mode, "undermining oversight"). The founder's approval was given in chat to another session and does not change that permission system, so the change was not forced through. It waits for the founder to wire it in, or to allow the session to. Until then the four look-alikes stay denied, with the file-edit advice from ADR 0027.
- **Records after the last checkpoint.** They are not signed yet, so cutting only those still passes `verify`. This cannot be detected from the local files in principle: a same-user process can rewrite every local file. The anchor (`verify --anchors`, `truncated`) or a copy held elsewhere catches it. A test pins this limit.
- **Threat model.** X3 and X6 are unchanged. Decision 2 opens one exact path for one operation; decisions 3 and 4 add checks.

## Consequences

- An agent can always stop its own run by creating `.krewkal/KILL`, under any policy.
- `krewkal run end` shows a presence prompt for every live run. Scripts that end runs need a person, or should use `run kill` (no presence) to stop a run. The prompt counts toward the prompt limits (3 per target per minute, 6 per 5 minutes overall, threat model X7): `init`, a start, two approvals, an end and a second start in five minutes use them all, and the next end must wait. `tests/e2e/test_lesson_injection.py` kills its second run for that reason.
- A daemon crash between a checkpoint and its record makes `verify` fail until the daemon starts again; the message says so.
- Tests: `tests/policy/test_kill_file_scope.py`, `tests/core/test_core_daemon.py::test_ending_an_active_run_needs_presence`, `tests/presence/test_cli_commands.py` (run end without presence, `init --hardened`, default init stays shadow-first), `tests/recorder/test_recorder_verify.py` (last record deleted fails, reopening completes the pair, unsigned tail limit) and `tests/policy/test_policy_file_and_rules.py` (packaged hardened policy equals the example).
