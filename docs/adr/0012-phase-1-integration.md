# 12. Phase 1 integration: one daemon, the recorder wired in, init and policy apply

Date: 2026-12-21

## Status

Accepted. Supersedes the "daemon slice" part of ADR 0010 (the interim `krewkal.daemon` package is removed). Items 2 and 8 are changed by [ADR 0013](0013-phase-1-review-fixes.md).

## Context

Phase 1 was built on four branches. The core branch built the daemon, store, keys and run lifecycle with an in-memory record sink and no presence mechanism. The presence branch built the presence check, hook shim, a first decision-engine slice and an interim daemon with a JSON-file run registry. The recorder branch built the hash chain and offline verify, not connected to anything. The safety branch built the guard checks. Merged as they were, a person could not start a run: `run.start` needs an applied policy, nothing applied one, and nothing wrote to the recorder.

## Decision

1. **One daemon.** The core daemon (`krewkal.core.daemon`) is the only daemon. The presence branch's `hook.decide`, `hook.context`, `approval.*` and `doctor.fix` handlers move into `krewkal.core.handlers` and use core's run manager and store. The interim `krewkal.daemon` package and its JSON run registry are removed; its tests now run against the core daemon.
2. **Presence.** The daemon's presence gate (core, 3 prompts per 60 s per target) wraps the presence branch's `SeamChecker`, which picks the guarded test mode or the platform mechanism. The presence branch's own `PresenceService` limit (6 per 5 minutes) is not on the daemon path; it stays for `doctor`'s status report. Both numbers are starting values and stay labelled unmeasured. On macOS the daemon builds the Swift helper on start when it is missing, except in test mode.
3. **Recorder.** `krewkald` opens the recorder on start and every record goes to the hash chain: run events, decisions, presence checks, approvals, policy applies, alerts and incidents. A signed checkpoint follows every run state change, policy apply and incident, and the shutdown checkpoint signs the rest. The recorder writes `daemon.started` and `daemon.stopped` itself. A decision whose record cannot be written fails with `recorder_unavailable`, which the shim turns into a deny.
4. **One key store.** The recorder's signing key is kept through core's keychain (`KeychainKeyStore`), so the OS-keychain-or-explicit-file-fallback decision is made once per home. The recorder's own key-store classes stay for its offline tests and tools.
5. **The chain is created on the daemon's first start**, not by a separate presence-checked `recorder.init` step. cli.md says `init` creates the chain and key through presence; but every presence check is itself recorded, so the chain has to exist first. Creating a chain and a key lowers no protection. `init` still applies the starter policy through presence.
6. **`krewkal init [<workspace>]`** creates the home, starts the daemon as a launchd or systemd user service (or, with `--no-service`, as a detached background process), writes a starter `.krewkal/policy.yml` with no rules, and applies it through the daemon with presence. `--insecure-file-keys` is passed to a background daemon only.
7. **Policy apply and rules.** `policy.apply` and `policy.status` are built, with `krewkal policy status|apply|check`. Apply validates against the schema, refuses YAML tags, anchors and aliases, requires a higher `policy_version`, times each command pattern in a child interpreter with a hard timeout (a pattern with catastrophic backtracking cannot hang the daemon), runs presence, and writes `policy.applied` with both hashes. The engine now evaluates `command` and `tool` rules from the approved copy. `path`, `egress` and `drift` rules are accepted but not evaluated yet, and apply says so.
8. **Run lookup for hooks.** A hook in a workspace is governed by the live run there. With no live run, the most recent run is used only if it was killed or expired, so that workspace stays blocked until a person starts a new run; after a normal end there is no run. When a run reaches a terminal state the daemon removes `runs/<run_id>/workspace`, so an old per-run kill file cannot block a later run in the same workspace.
9. **Pausing a paused run is a no-op** that returns the run unchanged (run.md has no paused-to-paused row, and making a run safer never fails).

## Consequences

- The phase 1 journey works end to end from the CLI: `tests/e2e/test_phase1_demo.py` from the checkout and `tests/journeys/test_new_user_phase1.py` from a freshly built wheel.
- The approved policy used for a run's hooks is the workspace's current approved copy, not a copy pinned to the policy hash the run started with. policy.md section 3 says running runs keep their policy; that needs the store to keep every approved version and is not built.
- Shim calls that are not tied to a registered agent are counted against the run's total caps only.
- `recorder.export`, `recorder.rotate_key` and the anchor methods still have no daemon handlers.
