# Status

Last updated: 2026-12-21.

Labels: **built** means code exists in this repository. **tested** means our own automated tests cover it. **planned** means nothing is written yet.

## Summary

The core package (daemon, run object, store, keys) is built and tested. This repository also contains the package layout, the build and CI setup, licence and provenance files, a `krewkal --help` command, and the design contracts in `docs/contracts/` that the build phases implement. Their schemas are checked against examples. The run, local API (core methods) and user config contracts are implemented; the others are designs.

## By area

| Area | State | Notes |
|---|---|---|
| Package layout, packaging, CI | built, tested | CI runs ruff, mypy, pytest, pip-audit and a gitleaks scan of the full history |
| Repository hygiene checks | built, tested | ASCII, banned names and clean-room identifiers over every text file. The check for copied Agent Mail identifiers (spec section 4.6) is not built: it needs a source list that does not come from reading Agent Mail source |
| `krewkal --help`, `--version` | built, tested | Smoke tests only |
| `krewkal verify` | built, tested | Offline, local chain or bundle; `--anchors` reads `[anchor]` from `config.toml` |
| Contracts (`docs/contracts/`) | written; schemas tested against examples | Not implemented. Items marked [verify] need the live tool matrix |
| core (daemon, run object, store, keychain) | built, tested | Two sockets, run state machine, caps, deadlines, kill files, encrypted store, keys. The recorder, policy engine and presence helpers are separate parts and are not wired into the daemon yet; the daemon uses an in-memory record sink and refuses presence-gated actions until a presence mechanism is connected |
| policy (decision engine, caps, deadline, rules) | planned | |
| CLI: `run start\|status\|pause\|kill\|resume\|end`, `approve`, `verify`, `doctor` (first slice) | built, tested | Through the admin socket; `run kill` works with the daemon down; `verify` reports that the recorder is not wired in yet |
| Human presence (macOS helper, Linux polkit and sudo fallback, test mode) | built, tested | The macOS helper is compiled and probed in tests; no test shows a real OS prompt. Linux paths are tested against stand-in `pkcheck` and `sudo` scripts, not a live polkit agent |
| Hook shim (`krewkal hook`) | built, tested | Claude Code, Codex, Cursor, Kiro CLI mappings from documentation; fixtures are not captured from live sessions yet. Shim p95 36 ms on one Apple M4 Pro (`proof/benchmarks/`) |
| Decision engine, first slice | built, tested | Run-state checks, self-protection and team-inbox built-ins, composition. Policy-file rules, caps and drift are planned |
| Daemon slice (split sockets, run registry, approvals) | built, tested | Interim run registry in JSON files; replaced by the core daemon and store at integration |
| Contracts (`docs/contracts/`) | written; schemas tested against examples | Not implemented. Items marked [verify] need the live tool matrix |
| core (daemon, run object, store, keychain) | planned | |
| policy (policy files, caps, rules beyond the built-ins) | planned | The engine slice above is built |
| board (posts, inbox, lessons) | planned | |
| recorder (chain, checkpoints, anchor, verify, bundles) | built, tested | Clean-room implementation of `recorder.md`. Tamper and property-based tests; anchor tested against a local bare repository only, no hosted remote yet. Not built: new chain segment after corruption, anchor credential from the keychain, bundle encryption (P1). Not yet wired into a daemon |
| guard (safety checks) | planned | Injection families and base64 detector are clean-room rewrites |
| recorder (chain, checkpoints, anchor, verify, bundles) | planned | Chain format and signer are clean-room rewrites |
| guard (safety checks) | built, tested | Clean-room design in `docs/contracts/safety-checks.md`. Held-out results on our own single-author test set are in `proof/safety-checks-eval.md`. Thresholds unmeasured; not yet wired to the board |
| judge (anthropic, openai_compatible, bedrock, decider) | planned | Off by default |
| connectors (Claude Code, Codex, Cursor, Kiro, Kiro Crew) | planned | No tool is live-tested in this repository yet |
| mcp server | planned | |
| console | planned | |
| integrations (Box, decider setup) | planned | |
| proof (scenarios, false-alert harness, live runs) | planned | |
| release (signing, SBOM, install script) | planned | |

## Evidence

One benchmark exists: hook shim latency on one machine (`proof/benchmarks/shim-latency-darwin.json`). No scenario results, live tool runs or recordings exist yet. `videos/library/MANIFEST.md` lists recorded clips; it has no entries.
