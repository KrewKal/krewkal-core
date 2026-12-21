# 13. Phase 1 review fixes: session binding, shim errors, prompt limits

Date: 2026-12-21

## Status

Accepted. Changes item 8 of [ADR 0012](0012-phase-1-integration.md) (run lookup for hooks) and item 2 (prompt rate limit).

## Context

An independent review of `main` after the phase 1 integration found four ways around the run controls and one way to mislead the presence prompt:

1. **cwd escape.** `hook.decide` found the run only from the hook's working directory. An agent in a paused or killed run could run `cd /tmp`; its later calls matched no run, fell back to `no_run` (`guide`, which proceeds) and escaped the kill, the pause, the caps and the policy rules. run.md section 3 step 3 says the caller's session maps to its run.
2. **Shim exit 1.** A deeply nested `tool_input` made the shim's JSON parser raise `RecursionError`. The shim exited 1 with a traceback. Claude Code and Codex treat any exit code other than 2 as a non-blocking hook error, so the call went ahead: the policy path failed open.
3. **Prompt flooding across targets (X7).** The presence gate limited prompts per target only. Every Confirm call opens a new approval id, so the limit never applied to a stream of approvals.
4. **`run end` as an escape.** `run end` needs no presence (cli.md, run.md), and after a normal end the workspace has no run. An agent at a cap could end its own run from the shell and carry on with no caps, deadline or rules.
5. **Padded approval input.** The approval prompt showed the first 200 characters of the input. Padding a command with spaces pushed its dangerous end out of view while the grant still matched the full input.

## Decision

1. **Sessions bind to runs.** A session (tool plus session id) joins the live run whose workspace it calls from. The binding is stored (hashed, in the store's metadata table) so it survives a daemon restart. Later calls from that session are governed by the run wherever the session's cwd is. A live run under the cwd still wins and rebinds the session. A run that ended normally releases it. Sessions the tool does not name (`unknown`) are never bound. The run's own workspace kill file is checked as well as the cwd's.
2. **The shim never exits with an uncaught exception.** Each path runs inside one handler: on the policy path any exception is the fail-closed deny (exit 2); context and observe stay silent (exit 0).
3. **Two prompt limits.** At most 3 prompts per 60 s per target (unchanged) and at most 6 per 5 minutes over all targets. Both are starting values and stay labelled unmeasured. This also settles the open question from integration: the presence branch's 6 per 5 minutes is now the overall limit on the daemon path.
4. **Agents cannot run `krewkal run end`.** `builtin.self_protection` treats it like `run start` and `run resume`. A person can still end a run from their own terminal without presence, as the contract says. As with the other self-protection rules, this is a name match: an agent that talks to the admin socket directly is not stopped by it.
5. **Approval summaries keep the end.** Runs of spaces are folded and a long input shows its start and end with a count of the characters not shown. The grant stays bound to the hash of the full input.

## Consequences

- A session that joined a run and then moves to another workspace with its own live run is governed by that run from then on.
- The session table grows by one row per session that joined a run. Nothing prunes it yet.
- Contract question left open: should `run end` need presence, or should `no_run` default to `deny` in a workspace whose last run ended while paused at a cap? Either would close item 4 at the daemon instead of in a name-matching rule.
