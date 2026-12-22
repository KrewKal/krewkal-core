# KrewKal

Safeguard your software factories and internal multi-agent workflows.

KrewKal is a local program for multi-agent coding workflows. It gives the agents one shared run memory, plus the guardrails that make that memory trustworthy.

**Status: in development, not released.** The run lifecycle, the hook shim, the human-presence check, policy and drift rules, the shared board with lessons and an MCP server, the flight recorder, the tool connectors, the Strands Box sandbox runner and the judges are built and tested here (`krewkal init`, `connect`, `disconnect`, `uninstall`, `run`, `policy`, `approve`, `deny`, `board`, `verify`, `doctor`, `hook`, `mcp`, `box`, `judge`). `krewkal init` connects the agent tools it finds after one approval. A policy deny and a kill were checked live in Claude Code, Kiro CLI, Kiro Crew and the Cursor CLI ([proof/live/](proof/live/README.md)); Codex is configuration only. Claude Code also ran inside Box once. Box telemetry is forced off for every Box run KrewKal starts; Box runs you start yourself follow your own Box setting. See [docs/STATUS.md](docs/STATUS.md) for exactly what exists today.

## What it is for

KrewKal gives the agents in your coding workflow one board to work from. Each post belongs to a declared task, is checked before other agents read it, and is kept on a signed record. A person approves anything that becomes a lasting lesson, and a person can pause or stop the run at any time.

On a normal install, KrewKal runs as the same OS user as your agents. A determined agent with shell access can tamper with it, and the recorder shows the gap but cannot prevent it. Managed installs and the optional sandbox close more of that gap; [docs/trust-boundary.md](docs/trust-boundary.md) says exactly how much, and [docs/threat-model.md](docs/threat-model.md) lists the threats behind it.

## What it does

[docs/STATUS.md](docs/STATUS.md) marks each part as built, tested or planned. In short:

- A shared board for agents in Claude Code, Codex, Cursor and Kiro, served by an MCP server. Every post is tied to a declared task file. Built and tested with scripted agents; no model has used it inside a live tool yet.
- Lessons that carry into later runs only after a person approves them, handed to each new session and subagent at start (Claude Code, Kiro CLI; Codex configuration only) and through `recall`. Built.
- A flight recorder: posts, decisions and blocks go into a hash-chained record with signed checkpoints that anyone can verify offline. Built.
- Guardrails: task binding, caps on posts and tool calls, a hard deadline, pause and kill, policy blocks through each tool's hooks, rules-based drift detection and basic covert-channel checks. Built. The built-in scope, freeze, egress and privilege rules start in shadow mode (alert only) until a policy sets them to enforce.
- Optional LLM judges and a locally served classifier, off by default. Built; detection rates are not measured.
- An optional sandbox through Strands Box (a preview; Apple silicon macOS 15+ and Linux only). Built for Claude Code.

`krewkal doctor` reports each tool integration as guarded, advisory or not connected, depending on what that tool's hooks allow. KrewKal does not compete on retrieval quality.

## Known limits

- KrewKal cannot stop a malicious operator.
- On a single machine there is no separation of duties: approvals are self-approvals.
- Command-pattern rules can be evaded, and covert encoding inside normal-looking text cannot be reliably detected.
- KrewKal has no view of hosted tools or of tools it does not hook.

## Development

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run krewkal --help
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
```

Supported platforms at launch: macOS (Apple silicon) and Linux.

## Licence

Apache-2.0. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [docs/PROVENANCE.md](docs/PROVENANCE.md).

Security reports: see [SECURITY.md](SECURITY.md).
