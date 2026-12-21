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
- Safety checks design (`docs/contracts/safety-checks.md`) and ADR 0006, written from public sources only.
- Safety checks in `src/krewkal/guard/`: injection-pattern families, encoded-text and high-entropy detection with re-scanning of decoded payloads, invisible, bidi, tag and look-alike character checks, a secret scanner with redaction, the post `scan` result shape and the quoted delivery format.
- Labelled safety-check corpus in `proof/safety-corpus/` with development and held-out splits, and an evaluation report on our own test set in `proof/safety-checks-eval.md`.

### Changed

- CI runs a pinned, checksum-verified gitleaks binary instead of gitleaks-action, which needs a licence key for organization repositories.
- Local API gains the methods that presence-gated CLI commands call; results now match the MCP tools.
- Setting names aligned across contracts; judge verdicts no longer pause runs at launch; the Linux sudo fallback refuses password-less sudo.
- Trust boundary and threat model no longer claim a split admin socket for Box (proposal X5).
- SECURITY.md says the security mailbox is not yet confirmed. NOTICE lists every planned Strands source and no longer states an unconfirmed copyright holder for Decider.
