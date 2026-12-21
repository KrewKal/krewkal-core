# 6. Recorder implementation decisions

Date: 2026-12-21

## Status

Accepted

## Context

`src/krewkal/recorder/` implements `docs/contracts/recorder.md`: the append-only hash chain, Ed25519-signed checkpoints, key entries and rotation, anchoring to a separate git remote, incident bundles with scrub presets, and offline verify. The code was written fresh from the contract under the clean-room rule in [ADR 0002](0002-clean-room-and-licence.md); the earlier guard package's audit and signing modules were not opened. Writing it exposed gaps and one contradiction in the contract.

## Decision

1. **Dependencies.** Ed25519 comes from `cryptography` (runtime dependency). Git operations use the `git` command line with fixed argument lists, no shell, hooks off and the system config ignored. `hypothesis` is a dev dependency for property tests. No network library is added; network work happens only in `git fetch` and `git push` to the configured anchor remote.
2. **Printable ASCII and safe integers.** Python's ASCII-escaped JSON matches RFC 8785 only for printable ASCII strings and integers a double holds exactly. Records, checkpoints, key entries and manifests are held to both, so the contract's JCS claim is true. Content objects may hold any text; their hash uses the same canonical form.
3. **Canonical lines.** Verify requires every line to equal the canonical JSON of its parsed value. Otherwise an edit that keeps the parsed value (for example the case of a `\u` escape) would pass.
4. **Checkpoint records.** Each checkpoint is followed by a `checkpoint` record that names it. Verify checks this both ways, which catches a deleted checkpoint line even without the anchor. The last marker is the only unsigned record on a cleanly stopped chain and is not reported as an unsigned tail. A missing last marker is a gap, because a crash between the two writes looks the same.
5. **Key order.** Checkpoint keys must follow the key path in order; a rotated-out key cannot sign later checkpoints. Rotation deletes the old private key from the key store.
6. **Exit codes.** `recorder.md` said 0, 1, 2 and 3; `cli.md` says 0, 1, 6 and 2 for usage. The CLI contract wins and `recorder.md` now points to it.
7. **Anchors.** Anchor commits are built with git plumbing in a scratch bare repository under `$KREWKAL_HOME/recorder/anchor-repo` and pushed as fast-forwards. The recorder refuses to push different bytes for an anchored path, and `keys.jsonl` on the remote must stay a prefix of the local file. Reading anchors walks every commit on the branch, so a later commit that edits an anchored checkpoint is reported as `anchor_rewritten` even if branch protection was missing.
8. **Bundles.** Reading never extracts to disk: only regular files with known names are read, at most 64 entries and 512 MiB. The manifest signature is checked after the chain checks; both run over the same in-memory bytes. Scrub patterns are written in `scrub.py` for this module; when the guard's secret scanner lands, `standard` should use it as well.
9. **Key stores.** macOS keychain through `/usr/bin/security` with the secret on stdin, Linux Secret Service through `secret-tool`, or a 0600 file fallback that adds a warning on every start. Tests use a temporary keychain file with a KrewKal-specific service name and check that the user's keychain search list is unchanged.
10. **API for the daemon.** `Recorder.create`, `open`, `append`, `checkpoint`, `tick`, `rotate_key`, `push_anchors`, `anchor_status`, `export` and `close`, plus `verify_local` and `verify_bundle`. Any append failure raises `RecorderUnavailableError`, which the daemon maps to `recorder_unavailable` (1019).

## Consequences

- A verifier in another language can recompute every record, checkpoint, key and manifest hash with a JCS library.
- A truncated and re-signed chain passes offline verify and fails only against the anchor, as the threat model states. Records after the last anchor can still be lost.
- Not built yet: chain segments after corruption (the recorder refuses to open a chain whose last line is partial instead of starting a new segment and writing `chain.gap`), the anchor credential lookup from the keychain (the daemon passes `GIT_SSH_COMMAND` or similar in `env`), and `age` encryption of bundles (P1).
