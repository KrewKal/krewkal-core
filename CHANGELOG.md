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

- Human-presence check: macOS LocalAuthentication helper compiled with `swiftc` at install time, Linux polkit with an `auth_self` action file and an opt-in sudo fallback that refuses password-less sudo, a prompt rate limit, single-use grants and a test-only scripted mode that cannot apply to a real home (ADR 0007).
- Hook shim `krewkal hook <tool> <event>` for Claude Code, Codex, Cursor and Kiro CLI: normalizes payloads to `krewkal.hook_event/1`, fails closed on policy hooks and open on context hooks, checks kill files without the daemon, and logs calls over the latency budget (ADR 0008).
- Decision engine first slice: run-state checks, `builtin.self_protection` and `builtin.team_inbox_write`, Strands-aligned composition, Confirm approvals bound to the request hash.
- Daemon slice with separate decision and admin sockets (ADR 0006), and CLI commands `run start|status|pause|kill|resume|end`, `approve`, `verify` and `doctor`.
- Shim latency benchmark with results in `proof/benchmarks/`.

### Changed

- The local API is served on two sockets, a decision socket and an admin socket (threat model X5).

- CI runs a pinned, checksum-verified gitleaks binary instead of gitleaks-action, which needs a licence key for organization repositories.
- Local API gains the methods that presence-gated CLI commands call; results now match the MCP tools.
- Setting names aligned across contracts; judge verdicts no longer pause runs at launch; the Linux sudo fallback refuses password-less sudo.
- Trust boundary and threat model no longer claim a split admin socket for Box (proposal X5).
- SECURITY.md says the security mailbox is not yet confirmed. NOTICE lists every planned Strands source and no longer states an unconfirmed copyright holder for Decider.
