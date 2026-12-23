# KrewKal

Safeguard your software factories and internal multi-agent workflows.

KrewKal is a local program for multi-agent coding workflows. It gives the agents one shared run memory, plus the guardrails that make that memory trustworthy.

**Status: launching soon; not released yet.** The run lifecycle, the hook shim, the human-presence check, policy and drift rules, the shared board with lessons and an MCP server, the flight recorder, the tool connectors, the Strands Box sandbox runner and the judges are built and tested here (`krewkal init`, `connect`, `disconnect`, `uninstall`, `run`, `policy`, `approve`, `deny`, `board`, `verify`, `doctor`, `hook`, `mcp`, `box`, `judge`, `report`, `lookback`, `trial`, `statusline`, `notify`; every command and option is in [docs/contracts/cli.md](docs/contracts/cli.md)). `krewkal init` connects the agent tools it finds after one approval. A policy deny and a kill were checked live in Claude Code, Kiro CLI, Kiro Crew and the Cursor CLI ([proof/live/](proof/live/README.md)); Codex is configuration only. Claude Code also ran inside Box once. Box telemetry is forced off for every Box run KrewKal starts; Box runs you start yourself follow your own Box setting. See [docs/STATUS.md](docs/STATUS.md) for exactly what exists today.

## What it is for

KrewKal gives the agents in your coding workflow one board to work from. Each post belongs to a declared task, is checked for injected instructions and hidden characters before other agents read it, and is kept on a signed record. Those checks miss a lot: on our own held-out test set (128 posts, 68 of them attacks, written by one author, not an independent benchmark) they flagged 46 of 68 attacks (67.6% recall) and withheld 29 of 68 (42.6% recall), with 2 false alerts and no withheld posts among the 60 benign ones ([proof/safety-checks-eval.md](proof/safety-checks-eval.md)). Flagged posts are still delivered, quoted and marked; only withheld posts are kept from readers. A person approves anything that becomes a lasting lesson, and a person can pause or stop the run at any time.

On a normal install, KrewKal runs as the same OS user as your agents. A determined agent with shell access can tamper with it, and the recorder shows the gap but cannot prevent it. Managed installs and the optional sandbox close more of that gap; [docs/trust-boundary.md](docs/trust-boundary.md) says exactly how much, and [docs/threat-model.md](docs/threat-model.md) lists the threats behind it.

## Quickstart

No package is published yet; install from a checkout of this repository (needs [uv](https://docs.astral.sh/uv/)). Then, in the repository your agents work in:

```sh
sh release/install.sh .        # from the checkout: puts krewkal on your PATH
krewkal lookback               # read-only: what your agents did in the last 14 days, and what KrewKal would do
krewkal init                   # home, daemon, starter policy (every rule in shadow), connects the agent tools it finds; one approval
krewkal run start --task "Add an email validator"   # one approval; or 'krewkal run start' alone, or a task file
krewkal board                  # what the agents posted, withheld posts marked
krewkal run kill               # stop the run now
krewkal report --since 1d      # today: posts shared, lessons, blocks, cost, one row per run
```

`krewkal lookback` needs no daemon and no run. It reads the Claude Code and Kiro CLI transcripts already on your machine, replays each tool call through KrewKal's rules and secret detectors, and prints risky calls that ran with no one asked, the same failure hit again by another agent or session (with the estimated cost of the repeats), files re-read by several subagents, and secrets (redacted, never shown), each with one line on what KrewKal would do. Nothing leaves the machine; `--json` and `--md` for sharing ([docs/contracts/lookback.md](docs/contracts/lookback.md)).

To block from the start instead of shadowing, use `krewkal init --hardened`: it writes the hardened example policy ([policy.valid.hardened.yml](docs/contracts/examples/policy.valid.hardened.yml)) with the scope, egress, privilege and delete built-ins and the training-job rules enforced, and `no_run: deny`, so agents in the workspace can do nothing until a run starts. Adjust its hosts and patterns to your repository. Plain `krewkal init` stays shadow-first.

`krewkal run start` without a task file writes a short default task under `.krewkal/tasks/` (titled after the repository and branch, or after `--task`), takes scope, egress, caps and deadline from the policy defaults, and says that it did. For narrower limits or a longer description, write a task file ([docs/contracts/task-file.md](docs/contracts/task-file.md)) and pass it: `krewkal run start tasks/email-validator.code-task.md`.

## What it does

[docs/STATUS.md](docs/STATUS.md) marks each part as built, tested or planned. In short:

- A shared board for agents in Claude Code, Codex, Cursor and Kiro, served by an MCP server. Every post is tied to a declared task file. Live Claude Code agents used the board in one factory run ([ADR 0022](docs/adr/0022-post-addressing-and-membership-from-a-factory-run.md)); the other tools are tested with scripted agents.
- Lessons that carry into later runs only after a person approves them, handed to each new session and subagent at start (Claude Code, Kiro CLI; Codex configuration only) and through `recall`. Built. No live agent session has yet been shown acting on an injected lesson.
- A flight recorder: posts, decisions and blocks go into a hash-chained record with signed checkpoints that anyone can verify offline. Built.
- Guardrails: task binding, caps on posts and tool calls, a hard deadline, pause and kill, policy blocks through each tool's hooks, rules-based drift detection and basic covert-channel checks. Built. The built-in scope, freeze, egress and privilege rules start in shadow mode (alert only) until a policy sets them to enforce (`krewkal init --hardened` writes one that does). Starting, resuming and ending a run need a person at the machine; pausing and killing never do, and an agent can always stop its own run with the workspace kill file.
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
