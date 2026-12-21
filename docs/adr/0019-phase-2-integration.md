# 19. Phase 2 integration

Date: 2026-12-21

## Status

Accepted. Changes [post.md](../contracts/post.md), [policy.md](../contracts/policy.md), [decision.md](../contracts/decision.md), [judge.md](../contracts/judge.md) and [STATUS.md](../STATUS.md).

## Context

Four tracks were built in parallel from `main` at 716cbc0 and merged here: policy and drift rules, the board with the MCP server, the tool connectors, and Box with the judges. Each track numbered its design record 0015 and each one left a seam open for another: drift rules on posts waited for the board, the board shipped with `judge="none"`, connectors held back their MCP entries until `krewkal mcp` existed, and two tracks stored a run's start limits in two different places. Each track also added its handler map to the daemon on its own line.

## Decision

1. **ADR numbers follow merge order.** Policy keeps 0015; board is 0016, connectors 0017, Box and judges 0018. Links and status lines were updated with the files.
2. **One place registers daemon methods.** `krewkal.core.registry` lists every track's handler map and merges them. A method defined in two maps, or one not listed in `METHODS` (the local API contract), raises at daemon start. A test checks that every merged track is served.
3. **One record of what a run started with.** The board's plain `run_scope:` meta key is dropped. `RunManager.run_scope` reads the encrypted run context that policy writes at `run.start` (scope, egress, freeze, channels, task text, criteria, reference paths).
4. **Drift rules run on every stored post.** `post.create` calls `core.handlers.post_drift` after the post is stored. Task binding and the post caps were already enforced by the board before storage, so a hard refusal from the monitor is not applied a second time. An enforce hit pauses or kills the run through the same path as PostToolUse writes. The post that crossed the threshold stays stored; the next post, inbox read or hook call is refused with `run_not_active`.
5. **The judge reviews a post before it is stored.** When the run's pinned policy names `judge.posts.profile`, the daemon's judge service reviews the redacted post synchronously, bounded by the judge's own timeout, and stores the verdict with the post. A `high` verdict stores it as `withheld: judge`. post.md described a queue with readers waiting up to `delivery_wait_ms`; reviewing before storage removes the window in which an unjudged post could be read, at the cost of a slower `post.create` (one judge round trip, a few seconds at most). `delivery_wait_ms` is accepted and unused. A judge error delivers the post with `judge="pending"`. A profile missing from the user config turns the judge off for the run with one alert.
6. **Acceptance evidence includes posts.** The end-of-run check reads the subject and body of the run's posts that are not withheld, besides the written paths. Withheld posts never count as evidence.
7. **Connectors write MCP entries now.** They already switched on when `krewkal.mcp.server` could be imported; after the board merge it can, so `krewkal connect` adds the KrewKal MCP server for each tool.

## Consequences

- An off-task post can pause a run with no hook call involved, and the multi-agent end-to-end test (`tests/e2e/test_multiagent_run.py`) shows it across real processes: three MCP servers, the daemon, the CLI and the shim.
- `post.create` latency now includes the judge when one is configured. Judges are off by default.
- A judge verdict still never pauses a run (judge.md section 5); only rules do.
- Open: an MCP membership and a hook membership of the same agent are still separate, so per-agent caps can count one agent twice. Kiro v3 and Cursor reads are still decided twice. Neither changed here.
