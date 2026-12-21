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

### Changed

- CI runs a pinned, checksum-verified gitleaks binary instead of gitleaks-action, which needs a licence key for organization repositories.
- Local API gains the methods that presence-gated CLI commands call; results now match the MCP tools.
- Setting names aligned across contracts; judge verdicts no longer pause runs at launch; the Linux sudo fallback refuses password-less sudo.
- Trust boundary and threat model no longer claim a split admin socket for Box (proposal X5).
- X5 accepted: the local API contract, threat model and trust boundary describe the decision and admin sockets.
- SECURITY.md says the security mailbox is not yet confirmed. NOTICE lists every planned Strands source and no longer states an unconfirmed copyright holder for Decider.
