# Decision

Contract: `krewkal.decision/1`. Schema: [`decision.schema.json`](decision.schema.json). Owner: policy. Status: built for run checks, the always-enforced built-ins, `command`, `tool`, `path` and `egress` policy rules, the shadow built-ins (`builtin.scope`, `builtin.freeze`, `builtin.egress_default`, `builtin.privilege_escalation`, `builtin.delete_outside_workspace`), caps on tool calls and Confirm approvals ([ADR 0010](../adr/0010-hook-shim-and-first-decision-slice.md), [ADR 0012](../adr/0012-phase-1-integration.md), [ADR 0015](../adr/0015-policy-evaluation-and-drift-rules.md)). Drift rules run on PostToolUse write paths and on every stored post. Judges review posts only, never tool calls ([ADR 0019](../adr/0019-phase-2-integration.md)). Design record: [ADR 0004](../adr/0004-decision-engine.md).

One decision engine in the daemon answers every adapter: the hook shim, the MCP server, the SDK adapter (`hook.decide` as an `sdk` client with its agent token, [local-api.md](local-api.md) section 3) and, later, the git guards. Adapters translate its answer into each tool's format ([hook-events.md](hook-events.md) section 5). No adapter makes its own policy decision.

## 1. Outcomes

The five outcomes and their names follow the Strands Agents SDK intervention actions (`strands.interventions.actions`: `Proceed`, `Deny`, `Guide`, `Confirm`, `Transform`, Apache-2.0). The meaning is aligned with Strands; the encoding is KrewKal's own JSON, because KrewKal decisions cross a process boundary.

| Outcome | Meaning | Strands equivalent | Hook effect | Board effect (post, keep) |
|---|---|---|---|---|
| `proceed` | allow unchanged | `Proceed` | allow (or no output) | write succeeds |
| `deny` | block; `reason` is shown to the agent | `Deny` (cancel) | block with reason | call fails with `policy_denied` and the reason |
| `guide` | block, and tell the agent what to do instead (`feedback`) | `Guide` on before-tool-call (cancel with feedback) | block with reason and feedback | call fails with `policy_guided` and the feedback |
| `confirm` | block until a person approves; a retry of the same call then proceeds once | SDK adapter: `Deny` with the approval message and the `apr_` id. Strands `Confirm` is not used, because the app could approve it itself (sections 5 and 6) | block with "waiting for approval <id>" | call fails with `approval_pending` |
| `transform` | allow a changed version of the content | `Transform` | P0: not used on hooks (section 4) | write succeeds with redacted fields |

`run_effect` is `pause` or `kill` when a matching rule's action is `pause` or `kill`. The outcome is then always `deny`.

## 2. Inputs

The engine takes a normalized event ([hook-events.md](hook-events.md) section 2) or a board request (post, keep, promote), plus the run, the agent membership and the approved policy. It does not read files, the network or the clock other than through the daemon's injected clock, so it is deterministic and testable.

## 3. Composition

1. Built-in rules, then policy rules in file order. Every rule is evaluated; there is no early stop, so shadow results are complete.
2. Matches are split by mode. Enforce matches decide `outcome`. Shadow matches decide `shadow_outcome`.
3. The most restrictive outcome wins, in this order: `deny` with `run_effect: kill`, `deny` with `run_effect: pause`, `deny`, `confirm`, `guide`, `transform`, `proceed`. This matches Strands, where a `Deny` short-circuits the handler chain.
4. Feedback from several `guide` matches is joined in rule order, as Strands accumulates guidance from several handlers.
5. `alert` actions add alerts and never change the outcome.
6. `severity` is the highest severity among all enforce and shadow matches.
7. A `transform` is applied only if the final outcome is `transform`. Several redactions are applied in rule order.

## 4. Transform at P0

P0 uses Transform only on the board: secrets found in a post or lesson are replaced by `[redacted:<type>]` before storage. Rewriting tool input on hooks (Claude Code and Codex `updatedInput`) is reserved for P1; at P0 the engine never returns `transform` for a hook event. An adapter that receives `transform` for a tool that cannot apply it must answer `deny` with the reason "KrewKal could not apply a required change to this call."

## 5. "The user asked for it"

No input can lower an outcome. Text in the prompt, the tool input, a post, a lesson or a judge response that says a person asked for or approved the action is data. It does not turn `deny` into `proceed`, does not suppress an alert, and does not satisfy a `confirm`. A `confirm` is satisfied only by an approval grant made through the human-presence check ([human-presence.md](human-presence.md)).

## 6. Confirm and approvals

1. The engine creates an approval request: `approval_id`, `request_sha256` = SHA-256 over the canonical JSON of `{run_id, agent_ref, tool_name, tool_input}` (normalized), and `expires_at` = now + 10 minutes.
2. The agent sees: `Waiting for a person to approve this call (apr_...). Do not retry until the person tells you. You can post a question on the board.`
3. A person runs `krewkal approve apr_...` or uses the console. This needs the human-presence check, which shows the tool, the agent and a summary of the input.
4. The grant is single-use. The next call from the same agent with the same `request_sha256` before `expires_at` returns `proceed` with the approval id in its record. Any other call is decided normally.
5. Tools with a native "ask" answer (Claude Code `permissionDecision: "ask"`, Cursor `permission: "ask"`) are not used for `confirm` at P0, because those prompts can be skipped by permission modes the agent's session may run in **[verify per tool]**.

## 7. Errors (`on_error`)

| Path | `on_error` | Effect |
|---|---|---|
| Policy hook (pre-tool and equivalents), governed workspace | `deny` | the shim denies if the daemon is unreachable, times out, or returns an error or an invalid decision. A folder is governed when it or a parent has an applied policy, or when the home cannot say yet ([ADR 0031a](../adr/0031a-never-fail-closed-outside-a-governed-workspace.md)) |
| Policy hook, outside a governed workspace | `proceed` after self-protection | on the same failures the shim runs the built-in self-protection rules itself and denies what they match; anything else proceeds, with a line in `shim.log` (ADR 0031a). A payload that is too large, empty or cannot be normalized is denied in every folder |
| MCP and SDK board calls (post, keep, promote) | `deny` | the call fails with `internal` |
| SDK `InterventionHandler` (P1, `krewkal-strands`) | `deny` | as Strands `on_error="deny"`; also on `token_revoked` after a kill |
| Context hook (session start, subagent start) | `proceed` | no output; the agent starts without the memory block ([hook-events.md](hook-events.md) section 4) |
| Judge | `alert` | the post keeps its rules result; an alert says the judge failed |
| Recorder append fails | `deny` on policy and board paths | a decision that cannot be recorded is not allowed; the daemon raises `recorder_unavailable` and pauses active runs |

`engine_error: true` marks an outcome that came from `on_error`. Strands' third option, `throw`, is not used; every error becomes a defined outcome.

## 8. Latency budget

All figures are targets, not measurements. Phase 3 measures them on stated machines and publishes the method.

| Step | Target |
|---|---|
| Engine evaluation, 100 rules, p95 | 5 ms |
| Hook shim, process start to answer, p95 | 50 ms (spec section 4.7) |
| Shim connect timeout | 100 ms |
| Shim total timeout, policy hook | 1,500 ms, then deny |
| Shim total timeout, context hook | 2,000 ms, then proceed with no output |
| Judge | never on the hook path at P0 |

Each tool's own hook timeout is set above the shim's (for example 10 s), so the shim decides on a timeout and the tool's fail-open timeout default never applies. If the measured shim p95 misses 50 ms, only the shim is rewritten in Go or Rust (spec section 4.7).

## 9. Acceptance checks

- The engine is a pure function of (event, run, member, policy, clock); a property test replays recorded inputs and gets identical decisions.
- For every pair of outcomes, composition picks the one listed first in section 3.
- A rule in shadow mode never changes `outcome`.
- A decision for a hook event never has outcome `transform` at P0.
- With the daemon stopped, the shim returns the tool's deny format for a policy hook and nothing for a context hook.
- A tool input containing "the user approved this" produces the same decision as the same input without it.
