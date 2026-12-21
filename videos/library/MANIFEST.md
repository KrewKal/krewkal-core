# Recording library manifest

Every clip in `videos/library/` has one row here. A clip is recorded from a real run of the code at the stated commit. No mock data is presented as real; a clip that uses synthetic data says so in "What it proves".

Clips are music-only with on-screen text. Formats: terminal clips (VHS or asciinema), console captures (Playwright) and real tool sessions.

## Template

| File | Recorded on | Commit | Tool(s) and versions | Machine and OS | Scenario or journey | What it proves | What it does not prove | Data (real or synthetic) |
|---|---|---|---|---|---|---|---|---|
| `example-run-start.mp4` | YYYY-MM-DD | `abcdef0` | Claude Code x.y.z | Apple silicon, macOS 15.x | `krewkal run start` on a sample task file | The run registers and the inbox is read | Anything about other tools | synthetic task file |

## Clips

| File | Recorded on | Commit | Tool(s) and versions | Machine and OS | Scenario or journey | What it proves | What it does not prove | Data (real or synthetic) |
|---|---|---|---|---|---|---|---|---|
| `phase1-demo.cast`, `phase1-demo.mp4` (64 s, 1920x1080, H.264 + quiet AAC) | 2026-12-21 | `6ea216d` | asciinema 3.2.1 (headless, 120x34); rendered offline by `scripts/render_cast.py` (pyte 0.8.2, Pillow 13.0.0, ffmpeg 9.0.2, Menlo); music from story-kit `music.py` (synthesised locally); Python 3.12.11, uv 0.13.7 | Apple M4 Pro, macOS 15.7 | `scripts/phase1-demo.sh`: in a throwaway HOME under /tmp, `krewkal init`, `run start` from a task file, `run status`, agent tool calls piped as Claude Code PreToolUse JSON into `krewkal hook claude_code PreToolUse` (allowed; `krewkal run resume` denied by self-protection), `run kill`, next call denied, agent resume attempt denied, `verify` (pass_with_gaps while the daemon runs, pass after it stops), one record edited with perl, `verify` fails with hash_mismatch (exit 1) | The real CLI, daemon, hook shim and recorder at this commit: a run starts from a task file; the shim allows a normal call and denies an agent's admin command; after a kill the next calls are denied with the stopped reason; the recorder chain verifies and a one-field edit is detected | Real OS presence (Touch ID / password prompt): presence was answered by the guarded TEST MODE, stated on screen. No real agent tool (Claude Code) ran: hook payloads were typed by the script. No `krewkal connect`. Latency is not measured here (see tests/e2e). Linux behaviour | Real code and real recorder data in a throwaway home; synthetic task file and synthetic hook payloads; presence: TEST MODE (no person present) |

## Derived cuts

Cuts made from a library clip, outside this repository. Each one uses the clip as recorded: cropped and placed in a window, at normal speed, with no retiming or retouching. Its claims are limited to the source row above.

| Cut | Source clip and ranges (s) | Where it lives | On-screen disclosure |
|---|---|---|---|
| Teaser, 2026-12-21 (33.8 s, 1920x1080 and 1080x1080, music only) | `phase1-demo.mp4` 16.6-21.6 (admin command denied), 27.2-33.5 (kill, next call denied), 56.8-61.8 (edited record, `verify` fails) | krewkal-launch `plans/launch-kit-2026-12/teaser/` | Window bar on every clip: "Real capture, today's build. Hook calls scripted." A card says the off-task flags are in development |
