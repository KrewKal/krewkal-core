# 5. Phase 0 review fixes to the contracts

Date: 2026-12-21

## Status

Accepted

## Context

An independent review of the phase 0 contracts, threat model and trust boundary found settings named differently in different files, CLI commands that need a presence check but had no daemon method to run it, user settings that no schema could express, two documents that promised more than the contracts define, and one example that reused an identifier from a clean-room source. No code implements the contracts yet, so every change below is compatible: no format version changes.

## Decision

1. **Setting names.** `run.md` uses `heartbeat.max_gap_s` and `post.md` uses `judge.posts.delivery_wait_ms`, the names in `policy.schema.json`.
2. **Local API.** Added the methods that presence-gated CLI commands call: `connector.connect` and `connector.disconnect`, `doctor.fix`, `uninstall`, `judge.add`, `judge.remove`, `judge.set_key`, `judge.allowed_hosts`, `judge.test`, the `judge.decider_*` methods, `box.profile`, `box.run`, `recorder.init`, `recorder.rotate_key`, `recorder.anchor_*` and `lesson.reject`. A command that needs presence always goes through the daemon; the CLI never makes the change itself. The results of `post.create`, `inbox.read` and `lesson.keep` now match `mcp-tools.md`.
3. **User config contract.** New `user-config.md` and `user-config.schema.json` (`krewkal.config/1`) for `$KREWKAL_HOME/config.toml`: judge profiles for `anthropic`, `openai_compatible`, `bedrock` and `decider`, the judge host allowlist, the anchor remote, the Linux presence fallback and Box provider packs. Secrets are keychain references only.
4. **Judge effect at P0.** A judge verdict alone never pauses or kills a run; `pause_on_severity` counts rules-based detections only. This matches the threat model (6.10, denial of service by a provider). The daemon checks that the decider's loopback port belongs to its own child process before use.
5. **sudo fallback.** The optional Linux sudo fallback refuses when `sudo` needs no password (threat model X8). The trust-boundary document now describes the fallback instead of saying sudo is never used.
6. **Box and the admin socket.** The trust boundary and threat model no longer say the Box profile allows only a decision socket. The local API has one socket; the split is proposed fix X5 and is not yet in the contracts.
7. **Recorder attribute names** used by `judge.md`, `box.md`, `human-presence.md` and the examples are listed in `recorder.md`, and a test checks the examples against that list.
8. **Clean room.** The quarantined-post example no longer uses a pattern-family name from the earlier guard package. A repository-wide test checks that identifiers from the clean-room parts (taken from that package's public contract document, stored as hashes) do not appear, alongside the ASCII and banned-name checks, which now cover every text file instead of only the contracts.

## Consequences

- Phase 1 to 4 engineers have one name per setting and a daemon method for every CLI command.
- The judge cannot stop work at launch; a faulty provider causes alerts and withheld posts only.
- The Box install level stays below "enforced" for admin methods until X5 is accepted and specified.
