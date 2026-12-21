# 6. Split decision and admin sockets

Date: 2026-12-21

## Status

Accepted (founder adopted threat-model fixes X1 to X12 as P0)

## Context

- ADR 0003 gave the daemon one Unix socket. Strands Box needs a boxed tool's hooks to reach the daemon, so a Box profile has to allow that socket.
- The same socket also served admin methods: resume, approvals, policy apply, connect, uninstall. A boxed tool that can reach the socket can call them (threat model X5). Presence still guards them, but the box should not reach them at all.

## Decision

1. The daemon serves two sockets in `$KREWKAL_HOME/run/` (0700), each 0600, with the same peer-uid check:
   - `krewkald.sock`, the **decision socket**: `daemon.health`, `hook.decide`, `hook.context`, `run.status`, `run.pause`, `run.kill`, and the board methods when they land. Stopping a run is always allowed here.
   - `krewkald-admin.sock`, the **admin socket**: every method, including the ones that start or resume runs, grant approvals, change policy, connect tools or change keys.
2. A method that is not served on a socket fails with `not_permitted` on it, before its handler runs. The per-client-kind table in local-api.md still applies on both sockets.
3. The hook shim, the MCP server and the SDK use only the decision socket. The CLI and console use the admin socket. A Box profile allows the decision socket path only.

## Consequences

- A boxed tool cannot reach an admin method even if it fakes `client.kind`.
- On a user install an unboxed agent can still open the admin socket; presence remains the control there, as before.
- Two socket paths must fit the OS limit for `sun_path`; the daemon refuses to start with a home path that is too long.
