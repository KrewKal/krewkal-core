# 31b. What an expired automatic run does

Date: 2026-12-24

## Status

Accepted: approved by the founder, 2026-12-24 (the recommended option, fall back to `no_run`). Changes [ADR 0030](0030-automatic-runs.md) ("Not changed": an automatic run that reaches its deadline kept the workspace blocked), [run.md](../contracts/run.md) sections 1, 2 and 8, [recorder.md](../contracts/recorder.md), [surfaces.md](../contracts/surfaces.md) section 3.3 and the X1 note in [threat-model.md](../threat-model.md). Self-protection, presence, kill files, approvals and fail-closed behaviour are not changed.

## Context

Automatic runs (ADR 0030) open a run without presence when an agent calls in to a workspace with an applied policy. The run has the policy's default deadline, which cannot be extended. Until now, an automatic run that reached its deadline expired and the workspace stayed blocked: every policy hook was denied until a person ran `krewkal run start` with presence. The starter deadline is now 8 h, but a developer who works past it, or leaves a long agent session going, still found the workspace frozen with no warning beyond a deny message.

The automatic run was never something the person asked for: it only adds the policy's rules and caps to calls that would otherwise get `no_run`. Freezing the workspace when it ends turns a convenience into a lock the person did not choose.

Two options were put to the founder (P0 build queue, Q9):

1. **Fall back to `no_run`** (recommended). When an automatic run expires, the workspace behaves as if no run exists, per the policy's `no_run` setting.
2. **Renewal.** Open a fresh automatic run at expiry, with caps counted over a rolling 24 h so totals never reset. The deadline would stop limiting automatic runs.

**Precondition checked in code.** Option 1 is only safe if rules the person has enforced still apply to calls outside a run. They did not: `_rule_matches` in `core/handlers.py` returned no matches when no run (and no trial) covered the call, so outside a run only self-protection, kill files and `no_run` applied. Falling back to `no_run` as the code stood would have silently stopped enforcing the person's rules. This change therefore also makes enforced rules apply outside runs (decision 2).

## Decision

1. **An automatic run that expires while active falls back to `no_run`.** When the deadline moves an *active* automatic run (`started_by.via: auto`) to `expired`, the daemon marks it as a fallback. In that workspace:
   - calls follow the policy's `no_run` setting, as if no run existed (starter policy: `guide`, so calls proceed; `deny` still blocks every call);
   - no new automatic run opens in its place: the deadline is not renewed. A person's `krewkal run start` (with presence) starts a new run as before, and once that run ends normally automatic runs resume;
   - a session that was bound to the expired run is released, as after a run that ended normally;
   - the run itself stays `expired`; `krewkal run status` and the recorder show it as before.

2. **Rules the person enforced apply outside runs.** For a policy hook with no run and no trial, the daemon evaluates the approved policy of the workspace that holds the call's `cwd`. Enforced `command`, `tool`, `path` and `egress` rules block or guide exactly as in a run. Built-ins whose mode the person set to `enforce` (`builtin.scope`, `builtin.egress_default`, `builtin.freeze`, `builtin.privilege_escalation`, `builtin.delete_outside_workspace`) use the limits an automatic run would get there: the policy defaults with no task front matter. Shadow rules and shadow built-ins only add a shadow outcome. This applies to every call outside a run in a governed workspace, not only after an expiry: after a run ends normally, or with `auto_run: false`, enforced rules still apply.
   - A rule whose action is `confirm` blocks the call instead, with a message that says approvals need a run and how to start one: approvals are tied to a run.
   - A rule whose action is `pause` or `kill` blocks the call; there is no run to pause or kill, so the decision's `run_effect` is `none`.
   - An enforced `alert` rule writes its `alert` record with no run id.

3. **Killed and paused runs keep their current behaviour and are never replaced.** A killed automatic run, a paused automatic run (including one that later passes its deadline while paused), and a person's run that expires all keep the workspace blocked until a person acts, exactly as before. Only an automatic run that was active when its deadline passed falls back. So a run paused at a cap cannot be escaped by waiting for its deadline.

4. **It is visible.**
   - A `run.expired_auto_fallback` record, actor `daemon`, with the run id, `krewkal.run.no_run` (the setting that now applies) and `krewkal.run.state_reason: deadline`. It is written once, next to the usual `run.state_changed`.
   - The status line shows `auto run expired: no run . krewkal run start` instead of `STOPPED: deadline` (state file field `auto_fallback: true`).
   - A session that starts in the workspace gets one context line: the automatic run reached its deadline, the `no_run` setting that applies, that enforced rules still block, and `krewkal run start`.

5. **Failure keeps the old behaviour.** The fallback loosens the workspace, so its `run.expired_auto_fallback` record is required and is written before the mark. If the record or the mark cannot be saved, the expired run keeps the workspace blocked, as before this ADR. Failing never loosens anything.

## Why not renewal

Renewal would make the deadline meaningless for automatic runs and needs new rolling-cap state. The fallback keeps the deadline's meaning (an automatic run ends and is never extended by an agent) and, with decision 2, keeps the person's enforced rules in force. It was the founder's choice.

## Residual risk

- **Caps and run built-ins stop after the fallback.** Caps belong to a run; outside one they do not count. Under `no_run: guide` or `proceed`, an agent can keep working after the deadline with the person's enforced rules, self-protection and kill files, but without caps, the board or lessons. This is the same as a workspace with `auto_run: false` and no run. A person who wants calls blocked after a run ends sets `no_run: deny` (the hardened policy).
- **An agent cannot use this to reset caps.** Waiting for the deadline does not open a fresh run with fresh caps; it moves the workspace to `no_run`. A run paused at a cap stays paused past its deadline. The idle-end path from ADR 0030 is unchanged.
- **Enforced rules outside runs can block calls that proceeded before.** That is the intent: a rule the person enforced now means the same thing inside and outside a run. The starter policy has no rules, so a starter workspace sees no change outside runs.

## Not changed

- `--hardened` (`no_run: deny`, `auto_run: false`): every call outside a person's run is still denied, before and after expiry.
- The deadline still cannot be extended; no API method takes a new deadline.
- Self-protection, kill files, presence actions, approvals, the context path (fails open) and fail-closed behaviour on the policy path.

## Tests

- `tests/core/test_auto_run.py`: an automatic run past its deadline leaves no governing run, writes `run.expired_auto_fallback`, and is not renewed; a bound session is released; a paused automatic run past its deadline, a killed automatic run and a person's expired run stay blocked and write no fallback record; a person can start a run after the fallback; the starter 8 h run past its deadline.
- `tests/presence/test_auto_run_hooks.py`: through the daemon's hook methods, a starter workspace 9 h in is not frozen and gets the context line; an enforced deny rule still blocks after expiry, a confirm rule blocks, a shadow rule does not, self-protection still denies; enforced rules block outside a run with `auto_run: false`; killed and paused automatic runs stay blocked past their deadline.
- `tests/presence/test_no_run_setting.py`: a hardened workspace still blocks after its run expires.
- `tests/surfaces/`: the status line for an expired automatic run, through the real daemon and in `render`.
