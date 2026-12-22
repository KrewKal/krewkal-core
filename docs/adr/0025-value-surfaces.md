# 25. Value surfaces: run summary, status line, notifications

Date: 2026-12-23

## Status

Accepted. Adds [surfaces.md](../contracts/surfaces.md). Changes [local-api.md](../contracts/local-api.md), [cli.md](../contracts/cli.md), [recorder.md](../contracts/recorder.md), [record.schema.json](../contracts/record.schema.json), [user-config.md](../contracts/user-config.md), [user-config.schema.json](../contracts/user-config.schema.json), [human-presence.md](../contracts/human-presence.md), [report.md](../contracts/report.md) and [STATUS.md](../STATUS.md).

## Context

`krewkal report` already counts, from content-free records, what the agents shared on the board and what KrewKal blocked. A person only sees it when they ask. Developers will not keep a tool whose value they never see, and they remove tools that interrupt them. A timed "you were protected" pop-up would also have to show a number, and the largest blocked-call number from real work so far was mostly false denies (ADR 0021).

So the plan is: interrupt only when a person must act; otherwise show the facts where the person already looks; lead with shared memory, then control, then cost; and never claim a saving.

## Decision

1. **End-of-run summary.** `run.end` and `run.kill` answer with a `krewkal.run_summary/1` document and the CLI prints it. Runs the daemon ends itself (deadline, kill file, policy or detection kill) and runs paused at a cap (which cannot resume) are summarised by the daemon's timer. Each summary is recorded once as `run.summarized` with integer counts. `krewkal report --run <id> --summary` rebuilds it offline from the signed chain.
2. **One counting path.** The report's loop became `krewkal.roi.report.Collector`, which counts one record at a time. The daemon feeds it every record it writes, so the live summary and the offline one use the same code and give the same numbers (tested across a daemon restart).
3. **Records drive the daemon side.** Both record sinks call an `observer` after each append. The `SurfaceWatcher` only counts and queues there; the timer thread does the rest. The store lock is never taken while the watcher lock is held, because records are written while the store lock is held.
4. **Restart.** On start, with the recorder in use, the watcher reads the records of live runs and all lesson approvals back from `records.jsonl` without verifying (verify stays the reader's job), so a summary covers the whole run.
5. **Status line from a file.** The daemon writes `$KREWKAL_HOME/surfaces/statusline.json` (run ids, states, counts and workspace root hashes; no paths). `krewkal statusline` reads it and prints one line; it never calls the daemon and imports only the standard library, through a fast path in `krewkal.cli.main` like the hook shim. It always exits 0, because Claude Code blanks the line otherwise.
6. **Status line install is opt-in and never overwrites.** Claude Code reads `statusLine` from settings only (a plugin cannot set it), so `krewkal statusline install` asks the daemon to add it to the user settings, with presence, only when none is set. With another value set it writes nothing, does not prompt, and prints the command for the person's own script. It is not part of `connect`, so `init` never changes the person's status line.
7. **Notifications are opt-in and content-free.** Off by default (`krewkal notify on`, presence). Only runs paused or stopped by KrewKal, calls waiting for approval and, with a second switch, kept lessons. Rate limits per event and 12 an hour in all; quiet hours hold back all but paused or stopped runs. The text carries a reason, a run id suffix and the command to type. Delivery passes the text as arguments to `terminal-notifier`, a fixed `osascript` run handler, or `notify-send`; never inside a script or a shell string.
8. **One new presence action**, `surfaces_change`, for `notify on|off|set` and `statusline install|remove`, with its polkit action. These are also admin commands for `builtin.self_protection`.
9. **A hand-edited config turns notifications off** and `surfaces.configure` refuses until it is restored, like judge settings: an agent that could edit the file should not be able to make KrewKal quieter or louder unseen.

## Consequences

- A person sees what the agents shared and learned at the end of every run without asking, and in Claude Code on every message after opting in.
- Lessons waiting for approval are counted from the whole chain, so a lesson approved after its run ends stops showing as waiting.
- Not built: the weekly digest, `mark-wrong` (so blocks a person disagrees with cannot be shown yet), quieting during OS Focus or Do Not Disturb, and status lines for tools other than Claude Code. The Claude Code status line behaviour comes from its documentation; no live session has shown the line yet.
- Whether people act on these surfaces or turn them off is not measured.
