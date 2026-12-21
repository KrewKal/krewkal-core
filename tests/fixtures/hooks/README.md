# Hook payload fixtures

One JSON file per (tool, raw hook event) in docs/contracts/hook-events.md section 3, at
`<tool>/<RawEvent>[.<label>].json`. They are built from the field lists on each tool's
official hooks page as read on 2026-12-21, not captured from live sessions yet. Fields
marked [verify] in the contract are best readings; the live tool matrix replaces these
files with captured payloads.
