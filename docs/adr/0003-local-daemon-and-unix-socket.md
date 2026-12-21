# 3. Local daemon and Unix socket

Date: 2026-12-21

## Status

Accepted

## Context

- KrewKal needs one place that holds run state, policy, the board and the recorder, and answers hooks from several tools within a tight latency budget (hook p95 target 50 ms).
- The earlier KrewKal agent served HTTP on 127.0.0.1 with a bearer token stored in a file. Any agent with shell access could read the token and call any endpoint, and the endpoint was open to every local user who could read the file.
- Agents run as the same OS user as the person. Nothing a same-user process does can be fully prevented by another same-user process. The design should be honest about this and make tampering visible.
- Policy hooks must fail closed and context hooks must fail open, so the hook path has to work, or fail in a defined way, even when the daemon is down.

## Decision

1. **One daemon, `krewkald`,** per user, run as a user service (LaunchAgent on macOS, systemd user unit on Linux). It holds the store, run state, decision engine, board, recorder, judge client and console.
2. **Unix domain socket API** at `$KREWKAL_HOME/run/krewkald.sock`: directory 0700, socket 0600, peer-uid check on every connection, JSON-RPC 2.0 framed as one JSON object per line. There is no bearer token and no TCP listener for the API. The console is the only TCP listener, on 127.0.0.1, served in-process ([local-api.md](../contracts/local-api.md)).
3. **Stdlib-only hook shim** (`krewkal hook`) opens one connection per hook call. It checks kill files itself before connecting, so a kill works without the daemon. It denies on policy paths and stays silent on context paths when the daemon cannot answer.
4. **Presence in the daemon.** Methods that lower safety run the OS authentication prompt from the daemon ([human-presence.md](../contracts/human-presence.md)). A same-user agent can call these methods but cannot complete the prompt.
5. **Tamper visibility:** heartbeat records, gap detection on start, signed checkpoints and an external git anchor ([recorder.md](../contracts/recorder.md)).
6. **Honest level.** A user install is "guarded". A separate service user for managed installs (spec decision 9.6) and Strands Box are the ways to close more of the gap.

## Consequences

- Other local users cannot reach the API, and no network client can.
- A same-user agent can still call the API, stop the daemon, or edit files. The docs say so next to the customer sentence. What it cannot do is pass a presence check, and stopping the daemon or truncating the chain shows up in heartbeat gaps and, with an anchor, in `verify --anchors`.
- The shim's per-call process start costs latency. If the measured p95 misses 50 ms, only the shim is rewritten in Go or Rust; the socket protocol stays.
- Windows (no `SO_PEERCRED`, different presence APIs) is out of scope at launch.
- Phase 1 must port the earlier agent's HTTP clients to the socket and remove the token file.
