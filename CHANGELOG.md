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
