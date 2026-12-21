# 4. Decision engine

Date: 2026-12-21

## Status

Accepted

## Context

- KrewKal reaches agents through several adapters: hooks for four tools, an MCP server, and later an SDK adapter for Strands and git guards. If each adapter decided policy on its own, the same call could be allowed through one path and blocked through another, and the recorder would show inconsistent reasons.
- The Strands Agents SDK (Apache-2.0) defines a small, well-tested set of intervention actions (`Proceed`, `Deny`, `Guide`, `Confirm`, `Transform`) and an `on_error` setting (`throw`, `proceed`, `deny`). `krewkal-strands` will implement Strands' `InterventionHandler`, so matching its vocabulary avoids a translation layer.
- Rules must be rolled out in shadow mode first and measured before they enforce (spec section 5.3).
- Text saying "the user asked for it" must never weaken a decision.

## Decision

1. **One engine in the daemon** decides for every adapter. Adapters only normalize input and render output ([hook-events.md](../contracts/hook-events.md), [decision.md](../contracts/decision.md)).
2. **Outcomes** are the five Strands action names with aligned meaning. The wire format is KrewKal JSON (`krewkal.decision/1`), since decisions cross a process boundary; callables such as Strands' `Transform.apply` are replaced by declared transforms (`redact` at P0).
3. **Composition:** every rule is evaluated; enforce and shadow matches are kept apart; the most restrictive enforce outcome wins (kill, pause, deny, confirm, guide, transform, proceed); guide feedback accumulates in rule order.
4. **`on_error`:** `deny` on policy and board paths, `proceed` on context hooks, `alert` for the judge. Strands' `throw` is not used; every error maps to a defined outcome.
5. **Confirm** is satisfied only by a presence-checked approval grant bound to the request hash, single use, 10-minute expiry. Tools' native "ask" prompts are not used for Confirm at P0.
6. **The engine is a pure function** of the event, run, membership, approved policy and an injected clock. It does no I/O, which keeps it fast and lets recorded inputs be replayed in tests and in the false-alert harness.
7. **No input can lower an outcome.** The judge can only raise severity.

## Consequences

- Hook, MCP and SDK paths give the same answer for the same input, and the recorder has one decision format.
- Shadow results come for free on every call, which is what the false-alert harness needs.
- Some tools cannot express every outcome (for example Transform on hooks, or per-agent identity on Codex tool calls). Adapters degrade to `deny` or mark the result advisory, and `doctor` reports it.
- The engine cannot read files or the network, so checks that need them (task-file re-hash, judge) run in the daemon around the engine and feed it results.
