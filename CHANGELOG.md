# Changelog

All notable changes to this project are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## Unreleased

### Added

- Repository layout, packaging (uv, Python 3.12) and a `krewkal --help` command.
- CI: ruff, mypy, pytest with coverage, pip-audit and gitleaks on macOS and Linux.
- Apache-2.0 licence, NOTICE, provenance record, security policy and contribution guide.
- ADR 0001 (record architecture decisions) and ADR 0002 (clean room and licence).
- Contracts in `docs/contracts/` for the run, task file, post, policy, decision, hook events, local API, recorder, MCP tools, CLI, judge, Box and human presence, with JSON schemas, examples and schema tests.
- ADR 0003 (local daemon and Unix socket) and ADR 0004 (decision engine).
- Contract for the user config (`config.toml`): judge profiles, anchor remote, presence fallback and Box provider packs, with a schema and examples.
- ADR 0005 (phase 0 review fixes).
- Repository-wide checks for ASCII text, banned names and identifiers from clean-room sources.
- Core: `krewkald` daemon serving the local API on a decision socket and an admin socket (0600 in a 0700 directory, peer-uid check, line-framed JSON-RPC with a 1 MiB limit), with the daemon, run and agent methods; a method table for every local API method with client-kind and socket rules.
- Core: encrypted SQLite store (AES-256-GCM content fields, FTS5 blind index, wrong-key refusal, data-key rotation with crash recovery); keychain access with an opt-in file fallback; device identity and recorder signing keys with a rotation hook.
- Core: run manager with presence-gated start and resume, latched kill files, non-extendable deadlines, per-agent and total caps, heartbeat gap pause, agent tokens and ASCII-only agent identifiers; tighten-only merge of task front matter and policy; presence gate with a prompt rate limit; user config loading with hand-edit detection; task-file loader; user service installer for launchd and systemd.
- ADR 0006 (split sockets, encrypted store, keys and run rules).
- Flight recorder (`src/krewkal/recorder/`): append-only hash chain with the content-free attribute rule, Ed25519-signed checkpoints, key entries and rotation, anchoring to a separate git remote, signed incident bundles with `strict`, `standard` and `none` scrub presets, and offline verify that detects edits, deletions, reordering and truncation (truncation after re-signing only against the anchor). Clean-room implementation of `docs/contracts/recorder.md`.
- `krewkal verify [--local | <bundle>] [--pin <key_id>] [--anchors] [--json]`.
- ADR 0007 (recorder implementation decisions). Recorder test vectors in `tests/vectors/recorder/`.

- Human-presence check: macOS LocalAuthentication helper compiled with `swiftc` at install time, Linux polkit with an `auth_self` action file and an opt-in sudo fallback that refuses password-less sudo, a prompt rate limit, single-use grants and a test-only scripted mode that cannot apply to a real home (ADR 0009).
- Hook shim `krewkal hook <tool> <event>` for Claude Code, Codex, Cursor and Kiro CLI: normalizes payloads to `krewkal.hook_event/1`, fails closed on policy hooks and open on context hooks, checks kill files without the daemon, and logs calls over the latency budget (ADR 0010).
- Decision engine first slice: run-state checks, `builtin.self_protection` and `builtin.team_inbox_write`, Strands-aligned composition, Confirm approvals bound to the request hash.
- Daemon slice with separate decision and admin sockets (ADR 0008), and CLI commands `run start|status|pause|kill|resume|end`, `approve`, `verify` and `doctor`.
- Shim latency benchmark with results in `proof/benchmarks/`.
- Safety checks design (`docs/contracts/safety-checks.md`) and ADR 0011, written from public sources only.
- Safety checks in `src/krewkal/guard/`: injection-pattern families, encoded-text and high-entropy detection with re-scanning of decoded payloads, invisible, bidi, tag and look-alike character checks, a secret scanner with redaction, the post `scan` result shape and the quoted delivery format.
- Labelled safety-check corpus in `proof/safety-corpus/` with development and held-out splits, and an evaluation report on our own test set in `proof/safety-checks-eval.md`.

### Changed

- Recorder contract: record strings are printable ASCII and integers stay within 2^53 - 1, so canonical JSON matches RFC 8785; verify exit codes follow `cli.md`; bundle content line format and verify finding codes are specified.
- `cryptography` is a runtime dependency; `hypothesis` is a dev dependency.
- The local API is served on two sockets, a decision socket and an admin socket (threat model X5).

- CI runs a pinned, checksum-verified gitleaks binary instead of gitleaks-action, which needs a licence key for organization repositories.
- Local API gains the methods that presence-gated CLI commands call; results now match the MCP tools.
- Setting names aligned across contracts; judge verdicts no longer pause runs at launch; the Linux sudo fallback refuses password-less sudo.
- Trust boundary and threat model no longer claim a split admin socket for Box (proposal X5).
- X5 accepted: the local API contract, threat model and trust boundary describe the decision and admin sockets.
- SECURITY.md says the security mailbox is not yet confirmed. NOTICE lists every planned Strands source and no longer states an unconfirmed copyright holder for Decider.
