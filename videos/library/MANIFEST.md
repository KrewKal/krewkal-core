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
