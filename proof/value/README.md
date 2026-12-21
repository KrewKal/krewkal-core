# Value benchmark 2: shared memory for agent teams

Measures what KrewKal's shared memory changes for a team of Claude Code agents (a lead and
three subagents) on tickets in a synthetic monorepo, in the three cases a static
`CLAUDE.md` cannot cover: knowledge found during a run (W1), a lesson pool too large to paste
(W2), and a repeat run a week later (W3). Design, hypotheses and analysis:
[PROTOCOL.md](PROTOCOL.md), committed before the counted runs.

Status (2026-12-21): baseline arms A and C stopped after rep block 1 (N = 1 per cell) when
Bedrock's daily token quota ran out; see [results/baseline/README.md](results/baseline/README.md).
Arm K has not run: KrewKal's board, MCP server and Claude Code connector are not on main yet.

## Layout

| Path | What |
|---|---|
| `repo/` | `harbor`, the synthetic monorepo agents work in |
| `build/build_repo.py` | generates the repo's per-package base files and `lessons/generated.toml` |
| `lessons/` | the 335-lesson pool (`generated.toml`, `handwritten.toml`) |
| `tasks.toml` | nine tickets, their quirks, grade flags and assessed lessons |
| `hidden/` | hidden tests, reference solutions and `verify.py` (never in a workspace during a run) |
| `harness/run.py` | runs the arms in isolated workspaces and homes, then grades |
| `harness/metrics.py` | metrics from Claude Code stream-json transcripts |
| `harness/grade.py` | workspace setup, tamper check, visible check, hidden tests |
| `harness/analyze.py` | medians, IQRs and cluster-bootstrap intervals; writes `SUMMARY.md` |
| `harness/k_arm.py` | arm K (KrewKal 2.0); refuses to start until the board and connector are on main |
| `results/<label>/` | `runs.jsonl` (one row per run), `summary.json`, `SUMMARY.md`; `raw/` is git-ignored |

## Run

```sh
proof/value/run_baseline.sh      # arms A and C; stops at the spend cap
proof/value/run_k.sh             # arm K, once the board, `krewkal mcp` and `connect` are on main
uv run python proof/value/harness/analyze.py --labels baseline,k
```

Environment: `KKVB_ROOT` (work dir, default `/private/tmp/kkvb`), `KKVB_MODEL` (default
`us.anthropic.claude-sonnet-4-6`), `KKVB_MAX_TURNS` (80), `KKVB_WALL_LIMIT` (1800 s). AWS
credentials come from `aws configure export-credentials --profile heisenberg` per run.
Nothing reads or writes the real `~/.claude*`, `~/.krewkal`, `~/.cursor`, `~/.kiro` or any other
tool home.

Re-derive transcript metrics without new agent calls:
`uv run python proof/value/harness/run.py --label baseline --summary-only`.
