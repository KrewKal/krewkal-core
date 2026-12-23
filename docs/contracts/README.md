# Contracts

These files define the formats and interfaces that the phase 1 to 4 work builds against, so the parts can be built in parallel. Each file states its owner (the `src/krewkal/` subpackage that implements it) and its status.

## Index

| Contract | Version | Schema | Owner |
|---|---|---|---|
| [Run](run.md): run object, deadline, caps, states, kill-switch files, agent tokens | `krewkal.run/1` | [run.schema.json](run.schema.json) | core |
| [Task file](task-file.md): agent-sop formats and KrewKal front matter | front matter `version: 1` | [task-frontmatter.schema.json](task-frontmatter.schema.json) | policy |
| [Post](post.md): kinds, limits, quoted delivery | `krewkal.post/1` | [post.schema.json](post.schema.json) | board |
| [Policy](policy.md): `.krewkal/policy.yml`, rules, approval | `krewkal.policy/1` | [policy.schema.json](policy.schema.json) | policy |
| [Decision](decision.md): outcomes, composition, `on_error`, latency | `krewkal.decision/1` | [decision.schema.json](decision.schema.json) | policy |
| [Hook events](hook-events.md): normalized event, per-tool mapping, answer formats | `krewkal.hook_event/1` | [hook-event.schema.json](hook-event.schema.json) | connectors |
| [Local API](local-api.md): Unix socket methods and errors | `krewkal.local_api/1` | (method params reference the other schemas) | core |
| [Recorder](recorder.md): records, chain, checkpoints, anchor, bundle, verify | `krewkal.record/1`, `krewkal.checkpoint/1`, `krewkal.key/1`, `krewkal.bundle/1` | [record.schema.json](record.schema.json) | recorder |
| [MCP tools](mcp-tools.md): `post`, `inbox`, `keep`, `recall`, `run_status` | `krewkal.mcp/1` | inline | mcp |
| [CLI](cli.md): commands, presence, exit codes | | | cli |
| [Judge](judge.md): adapters, refusals, verdict, decider | `krewkal.judge/1` | [judge-verdict.schema.json](judge-verdict.schema.json) | judge |
| [Box](box.md): profile generation, telemetry off, deny ingest | `krewkal.box/1` | | integrations |
| [Human presence](human-presence.md): which actions, macOS and Linux | `krewkal.presence/1` | | core |
| [Safety checks](safety-checks.md): families, encoding and Unicode checks, secret scan, verdicts, quoted delivery | (no data format) | | guard |
| [User config](user-config.md): `config.toml` judge profiles, anchor remote, presence fallback, Box packs | `krewkal.config/1` | [user-config.schema.json](user-config.schema.json) | core |
| [Reports](report.md): near-miss digest, run cost, shadow trials | `krewkal.report/1`, `krewkal.trial_report/1` | [report.schema.json](report.schema.json) | roi |
| [Lookback](lookback.md): read-only replay of existing agent transcripts | `krewkal.lookback/1` | inline | lookback |
| [Value surfaces](surfaces.md): end-of-run summary, Claude Code status line, notifications | `krewkal.run_summary/1`, `krewkal.statusline/1` | inline | surfaces |

Shared definitions (ids, timestamps, hashes, caps, globs, host patterns) are in [common.schema.json](common.schema.json). Examples used by the tests are in [examples/](examples/).

Design records: [ADR 0003](../adr/0003-local-daemon-and-unix-socket.md) (daemon and socket), [ADR 0004](../adr/0004-decision-engine.md) (decision engine), [ADR 0005](../adr/0005-phase-0-review-fixes.md) (phase 0 review fixes), [ADR 0006](../adr/0006-core-sockets-store-and-keys.md) (split sockets, encrypted store, keys and run rules), [ADR 0007](../adr/0007-recorder-implementation.md) (recorder), [ADR 0008](../adr/0008-split-decision-and-admin-sockets.md) (split sockets, presence branch view), [ADR 0009](../adr/0009-human-presence-implementation.md) (human presence and test mode), [ADR 0010](../adr/0010-hook-shim-and-first-decision-slice.md) (hook shim and first decision slice), [ADR 0011](../adr/0011-safety-checks.md) (safety checks), [ADR 0012](../adr/0012-phase-1-integration.md) (phase 1 integration), [ADR 0013](../adr/0013-phase-1-review-fixes.md) (phase 1 review fixes), [ADR 0014](../adr/0014-contract-edits-from-live-spikes.md) (contract edits from the live tool spikes).

## Conventions

- **Schemas** are JSON Schema 2020-12 with `$id` under `https://krewkal.dev/schemas/`. Cross-file references are relative (`common.schema.json#/$defs/...`). Objects use `additionalProperties: false` unless a field is meant to be open.
- **Versions.** Each contract has a format version in its `schema` value (`krewkal.<name>/<n>`). These are data-format versions so readers can tell formats apart; they are not product version numbers and do not appear in marketing.
- **Ids** are a type prefix, `_`, and a 26-character ULID in Crockford base32 (`run_`, `post_`, `agt_`, `les_`, `rec_`, `dec_`, `apr_`, `alr_`, `chn_`, `bdl_`, `trl_`). `task_id` is derived ([task-file.md](task-file.md) section 4).
- **Times** are RFC 3339 UTC with `Z`, milliseconds optional.
- **Hashes** are `sha256:` and 64 lowercase hex characters. Canonical JSON and domain prefixes are defined once in [recorder.md](recorder.md) section 3.
- **No floats** in anything that is hashed or signed.
- **ASCII** in all user-facing text the daemon generates.
- **[verify]** marks a vendor fact confirmed neither by an official page nor by a live run. It must pass the live tool matrix before external copy relies on it. "Observed" marks a vendor fact seen in a live run; a live run wins over a vendor page.

## Changing a contract

1. Write an ADR in `docs/adr/` that says what changes and why ([ADR 0001](../adr/0001-record-architecture-decisions.md)).
2. A compatible change (a new optional field, a new enum value readers can ignore) keeps the version. An incompatible change bumps it (`/1` to `/2`), and readers must accept both for one release.
3. Update the schema, the examples and `tests/test_contract_schemas.py` in the same pull request.
4. The recorder formats (`krewkal.record`, `krewkal.checkpoint`, `krewkal.key`, `krewkal.bundle`) are never changed in place: old chains must keep verifying.

Clean-room parts ([ADR 0002](../adr/0002-clean-room-and-licence.md)) are designed here before any code is written. The recorder format and signing in [recorder.md](recorder.md) are such a design. The safety-check pattern families and the encoding detector are designed in [safety-checks.md](safety-checks.md).
