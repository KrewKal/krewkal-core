# 10. Hook shim and the first decision slice

Date: 2026-12-21

## Status

Accepted. The daemon slice (point 4) is superseded by [ADR 0012](0012-phase-1-integration.md): its handlers now run in the core daemon and `krewkal.daemon` is removed.

## Context

- hook-events.md defines the shim; decision.md defines the engine; run.md defines the checks on every call. Phase 1 needs a working path from a tool's hook to a decision before policy files, caps and the board exist.
- The shim runs once per tool call, so its start-up time is the latency budget (p95 target 50 ms).

## Decision

1. **Shim** (`krewkal.connectors.shim`), standard library only, run as `python -I -m krewkal.connectors.shim` by hooks (X4) or as `krewkal hook`, which dispatches before any other import. Policy, context and observe are three separate functions. Policy fails closed (tool's deny format, exit 2); context fails open (no output, exit 0); observe never blocks. Kill files are checked with `stat` before any socket call. Each call is timed and a call over 50 ms is logged to `logs/shim.log`.
2. **Answers.** Proceed is an empty answer for Claude Code, Codex and Kiro CLI, never "allow" (X10); Cursor gets `{"permission": "allow"}` as its contract requires. Deny, guide and confirm render as the tool's deny with reason and feedback; transform on a hook becomes deny.
3. **Engine slice** (`krewkal.policy.engine`), a pure function: run checks (no run, paused, killed, expired, ended, deadline passed, kill file) and the always-enforced built-ins `builtin.self_protection` and `builtin.team_inbox_write`, composed by the Strands-aligned order (kill, pause, deny, confirm, guide, transform, proceed). Self-protection covers KrewKal admin commands, writes to the KrewKal home, `.krewkal/` and managed tool settings, stopping the daemon together with a settings edit (X3) and `disableAllHooks` (X6). Kill-file creation is always allowed. Policy-file rules enter through `rule_matches` in a later slice.
4. **Daemon slice** (`krewkal.daemon`): socket servers, method table with client kinds and sockets, a JSON-file run registry, approvals and the presence service. It is interim: the core branch's daemon and encrypted store replace the transport and registry at integration, and these handlers and providers plug into its method registry and presence seam (`SeamChecker`).
5. **Thresholds** in this slice (prompt rate limit, self-protection patterns) are starting values, labelled unmeasured until the false-alert harness sets them.

## Consequences

- Measured on one Apple M4 Pro: shim p50 33 ms, p95 36 ms over 1,000 warm calls (`proof/benchmarks/`). Other machines and cold starts are not measured yet.
- Self-protection matches by path and command name and can be evaded; presence is the real control. False alerts on ordinary commands that mention a protected path together with a writing command are possible until measured.
- The vendor field names marked [verify] in hook-events.md are mapped on the best reading; the hook fixtures in `tests/fixtures/hooks/` are built from documentation, not captured sessions.
