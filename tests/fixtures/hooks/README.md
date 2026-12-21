# Hook payload fixtures

One JSON file per (tool, raw hook event) in docs/contracts/hook-events.md section 3, at
`<tool>/<RawEvent>[.<label>].json`. Most were built from the field lists on each tool's
official hooks page as read on 2026-12-21.

These follow the shape of payloads captured in the live spike runs of 2026-12-21 (ADR
0014), with ids and paths replaced:

- `claude_code/PreToolUse.mcp-plugin.json` (Claude Code 2.1.353, plugin MCP server)
- `kiro_cli/PreToolUse.v3-subagent.json` (Kiro CLI 3.5.0, v3 engine)
- `kiro_crew/PreToolUse.json` and `kiro_crew/PreToolUse.mcp.json` (Kiro Crew 0.13.1)
- `cursor/preToolUse.mcp.json` (cursor-agent CLI 2026.11.22)

Fields still marked [verify] in the contract are best readings; the live tool matrix
replaces the remaining files with captured payloads.
