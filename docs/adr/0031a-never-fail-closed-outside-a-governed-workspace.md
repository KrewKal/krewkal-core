# 31a. Never fail closed outside a governed workspace

Date: 2026-12-24

## Status

Proposed. Needs the founder's sign-off before merge. Changes the policy-hook failure rule set by [ADR 0010](0010-hook-shim-and-first-decision-slice.md), [decision.md](../contracts/decision.md) section 7, [hook-events.md](../contracts/hook-events.md) sections 3 and 4, and [threat-model.md](../threat-model.md) (two-hook-paths design point, T1 kills the daemon). Self-protection, presence and approvals are not changed.

## Context

The hook is installed user-wide, so it runs on every tool call in every folder, including folders where nobody ran `krewkal init` or `policy apply`. Until now the policy path failed closed on every error: when the daemon was unreachable, timed out, answered with an error or answered with something that was not a valid decision, the shim denied the call, without knowing whether the folder was governed at all.

In daily use this blocked ordinary work in projects KrewKal does not govern. Field report: a read-only `git grep` was blocked in a project with no run and no policy; several fail-closed blocks came from folders with no applied policy; on a loaded machine many shim calls ran over budget (peaks near the 1.5 s policy timeout), and every one that crossed it became a block. A tool that blocks work in folders the person never put under it is the failure mode people uninstall a background agent for.

Fail-closed exists so that killing or starving the daemon does not switch policy off in a workspace that has one. Outside such a workspace there is no policy to switch off. The one control that applies everywhere is built-in self-protection (`builtin.self_protection` and `builtin.team_inbox_write`): agents may not write KrewKal's home, any `.krewkal/` folder or the hook settings of connected tools, may not read KrewKal's home, and may not run KrewKal admin commands. Those rules are pure functions of the call and need no daemon state.

## Decision

1. **On any policy-path failure after the call is normalized** (daemon unreachable, timeout, error answer, invalid answer), the shim checks for a governed workspace at or above the call's `cwd`:
   - **Governed** (a marker for an applied policy at or above `cwd`): fail closed, as before.
   - **Unknown** (the home has a store but no marker folder yet: a home from before this change whose daemon has not started since): fail closed.
   - **Ungoverned**: the shim runs the built-in self-protection rules in its own process, with the same functions the daemon uses (`policy/self_protection.py`, `check` with no workspace, as the daemon does for a call outside any run). A match is a deny with the same reason text the daemon gives. Anything else is allowed (for Claude Code, Codex and Kiro: no output, exit 0; for Cursor: `{"permission": "allow"}`, the same answer a daemon `proceed` gives).

2. **Payloads that cannot be checked are always denied.** A payload over 1 MiB, an empty payload, or one that cannot be normalized (not JSON, not an object, unknown event) is denied in every folder, because self-protection cannot be checked without the call. An unexpected exception in the shim is still a deny. *Difference from the queue brief:* the brief listed "normalise error" among the failures that fall back to the ungoverned check; that would let an oversized write to a protected path through unchecked, so it stays fail-closed.

3. **Kill files keep priority.** They are checked before the daemon is asked, as before, and deny in every folder.

4. **The governed marker.** The approved copy of a policy lives in the daemon's encrypted store, which the shim cannot read. So the daemon also keeps one file per workspace with an applied policy: `$KREWKAL_HOME/governed/<hex SHA-256 of the workspace root path>` (the store's `root_sha256` without its prefix; folder 0700, files 0600).
   - `policy.apply` writes the marker **before** it stores the newly applied policy; if the marker cannot be written, the apply fails and nothing changes.
   - On every start the daemon writes a marker for every applied policy already in the store. On a home without the folder it builds the full set in a temporary folder and renames it into place, so the shim never treats a partial set as final.
   - Markers are never removed by the daemon. A stale marker only keeps a folder fail-closed.
   - The shim walks up from the real path of `cwd` to `/` (at most 64 levels, the same walk the daemon uses to find the applied policy) and stats one file per level. It caches nothing between calls and writes nothing.
   - The editable `.krewkal/policy.yml` is not the signal: a folder is governed only once a person has applied a policy, with presence.

5. **Every fallback is logged** to `$KREWKAL_HOME/logs/shim.log` with its reason, so dogfood and the trial can count them: `...; ungoverned, allowed`, `...; ungoverned, self-protection deny`, `...; fail-closed (governed workspace <root>)`, `...; fail-closed (governance unknown)`, and `...; fail-closed` for payloads that cannot be checked.

6. **Cost.** The extra work happens only when the daemon gave no answer: a few `stat` calls and, outside a governed workspace, one import of the self-protection module. The usual path (daemon answers) is unchanged. Measured on one Apple silicon laptop: daemon down, ungoverned, process start to answer p50 about 42 ms and p95 about 49 ms, inside the 50 ms budget (decision.md section 8).

## Residual risk

- **Removing the marker.** An agent that deleted a workspace's marker would turn that workspace "ungoverned" while the daemon is down. The marker sits inside `$KREWKAL_HOME`, which self-protection denies agents both reading and writing, by file tools and by shell commands that name it; the daemon also rewrites missing markers on its next start. The same path-and-command matching limits apply as for every self-protection rule (threat model X3): a determined agent can evade pattern rules on a user install.
- **A session that leaves its run's workspace.** The daemon keeps a session bound to its run when the session's working directory moves (`cd /tmp`), so a paused or killed run's caps still apply there. The shim cannot see that binding without the daemon. With the daemon down, a call from such a session in an ungoverned folder is allowed after the self-protection check. Killing or stopping the daemon is itself on the self-protection list. A per-session marker would close this; it is left for a later change.
- **Ungoverned folders lose only what they never had.** Outside a governed workspace the daemon applies no policy rules, caps or runs (runs and trials need an applied policy), so the fallback drops nothing but the daemon's record of the call.
- **The user's home folder.** The shim takes the user's home folder from the hook process's `HOME`, as the daemon takes it from its own environment.

## Not changed

- Self-protection rules, their reasons, presence actions and approvals.
- Fail-closed in a governed workspace, including when the daemon answers with an error or garbage.
- The context path (fails open) and the observe path (never blocks).
- Answer formats per tool (hook-events.md section 5).
