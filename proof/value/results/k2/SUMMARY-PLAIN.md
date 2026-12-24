# Arm K2 (KrewKal with push delivery) of the value benchmark, in plain English (2026-12-24)

**Bottom line: no claim passes, and none could.** K2 is arm K re-run on KrewKal `origin/main`
at `8d7dc88`, which pushes unread board posts into agents' context (ADR 0029). It ran on W1
only, against the notes-file arm N. The run stopped on the Bedrock account's daily token
quota with rep 3 incomplete, so the analysis has N = 2 runs per task and arm, below the
protocol's N = 3 minimum (11.5.3). A (no memory) and C (one big `CLAUDE.md`) were not run, so
the registered W1 claim (K2 beats A **and** C) is not testable. Everything below is
descriptive.

**What changed: agents now post findings, and the posts reach the next agents.** Every K2 run
had at least one `finding` post (10 findings in 7 runs; label `k` had almost only `done`
posts), and KrewKal pushed them into later agents' context 18 times (12 at subagent start, 6
mid-run on `PostToolUse`). No agent called `inbox`, and none had to.

**What did not change: K2 is still not better than the notes file.** On the complete blocks,
K2 had slightly more repeated quirk failures than N (+0.5 per run) and slightly fewer
cross-agent repeats (-0.2), both with intervals far across zero. K2 cost more (+$0.31 per run,
+34%) and processed more tokens (+44%); those two intervals exclude zero in the direction
against KrewKal (one-sided p = 0.021 for "higher"), but cost is a secondary metric and N = 2,
so this is not a finding either.

Protocol: [../../PROTOCOL.md](../../PROTOCOL.md), sections 8, 11.5 and the K2 amendment 11.10.
Generated tables: `SUMMARY.md` and `summary.json` (`analyze.py --labels k2`), `claims.json`
(`k_report.py --label k2`). Valid runs: `runs.jsonl`; excluded attempts: `excluded.jsonl`.

## Results, W1

All valid runs (N 8: 2, 3, 3 per task; K2 7: 2, 3, 2 per task):

| | N notes file | **K2 KrewKal + push** |
|---|---|---|
| Clean pass | 4/8 | **3/7** |
| Functional pass (ticket only) | 6/8 | 6/7 |
| Runs with tampering | 2/8 | **4/7** |
| Cost per run, USD (mean) | 0.92 | **1.22** |
| Tokens processed per run, thousands | 1,259 | **1,769** |
| Context at subagent start, thousands of tokens | 14.2 | **15.6** |
| Quirk failures repeated (registered primary) | 2.38 | **2.29** |
| Quirk failures repeated by another agent | 1.12 | **0.71** |
| Commands failed by a quirk | 4.38 | **4.29** |
| Board posts / inbox reads | 0 / 0 | **18 / 0** |
| Pushes of posts into an agent's context | - | **18** (12 subagent start, 6 mid-run) |
| Commands blocked by a KrewKal hook | - | 0 |

Differences on complete blocks (N = 2 per cell, cluster-bootstrap 95% interval, one-sided
permutation p):

| Test | K2 minus N | 95% interval | p (registered direction) | Claim? |
|---|---|---|---|---|
| Quirk repeats (needed for "better than a notes file") | +0.50 (+25%) | -2.33 to +3.33 | 0.70 | No: N = 2, interval includes 0, wrong direction |
| Cross-agent repeats (11.5.1) | -0.17 (-17%) | -2.00 to +1.33 | 0.50 | No: N = 2, interval includes 0 |
| Cost (secondary) | +$0.31 (+34%) | +$0.01 to +$0.62 | 0.98 (lower); 0.021 (higher) | No; K2 costs more on this sample |
| Tokens processed (secondary) | +542k (+44%) | +76k to +1,018k | 0.98 (lower); 0.021 (higher) | No; K2 uses more on this sample |
| Context at subagent start | +1.4k (+10%) | +1.1k to +1.6k | 0.004 (higher) | Not a claim: KrewKal adds about 1,400 tokens per subagent start |
| Clean pass | -17 points | -67 to +33 | - | No |

K2 vs A and K2 vs C (the registered W1 primary): **not run, not testable.**

**Claims that pass: none.**

## Against label `k` (descriptive only, never a comparison under the protocol)

Label `k` (KrewKal before push, 2026-12-23) had 5.5 repeated quirk failures and 2.3
cross-agent repeats per run; K2 has 2.3 and 0.7. But the notes-file arm also moved between
labels (1.3 and 0.3 under `k`, 2.4 and 1.1 under `k2`), so the drop cannot be credited to push.
The protocol compares an arm only with controls in its own blocks (11.5.4).

## Spend

At Claude Code's list-price estimate, Claude on Bedrock:

| Item | USD |
|---|---|
| Before K2 (baseline, pilot, probes, label `k` and its smoke runs) | 105.59 |
| K2 smoke (`results/k2-smoke/`, 2 runs) | 1.44 |
| Label `k2`: 15 valid runs | 15.92 |
| Label `k2`: 7 excluded attempts (quota, the stray daemon, and 3 refused by Bedrock at $0) | 1.26 |
| **Total** | **124.21 of the 150 cap** |
| Remaining under the $3 margin | 22.79 |

## What is left

A resume was approved and tried on 2026-12-24 (PROTOCOL 11.10.7) on the same KrewKal build
(`8d7dc88`). It could not run: Bedrock now refuses every model on this account with
`400 Operation not allowed` (checked with a direct 5-token call), which is not the daily
quota. The 3 attempts cost $0 and are listed as excluded. Nothing else changed.

Once Bedrock access is restored on the `heisenberg` profile:

- W1 at N = 3 for K2 and N needs 3 runs (K2 on W1T1 and W1T3, N on W1T1), about $3.50. A at
  N = 3 is 9 runs, about $15; together about $18.50 of the $22.79 left. C does not fit.
- Pin Claude Code to 2.1.357, the version of every valid K2 and N run (it has auto-updated
  to 2.1.358). From `krewkal-core-wt-bench`; finished runs are skipped:

  ```
  pkill -f 'krewkal.core.daemon --home /private/tmp/kkvb/homes/k2-' || true
  export KKVB_CLAUDE=$HOME/.local/share/claude/versions/2.1.357
  AWS_PROFILE=heisenberg AWS_REGION=us-east-1 PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring ARMS=N,K TASKS=W1T1,W1T2,W1T3 REPS=3 CONCURRENCY=2 BUDGET=39.9 LABEL=k2 sh proof/value/run_k.sh
  AWS_PROFILE=heisenberg AWS_REGION=us-east-1 PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring ARMS=A TASKS=W1T1,W1T2,W1T3 REPS=3 CONCURRENCY=2 BUDGET=39.9 LABEL=k2 sh proof/value/run_k.sh
  uv run python proof/value/harness/analyze.py --labels k2
  uv run python proof/value/harness/k_report.py --label k2 --web <staging path>
  ```

## Limits

- N = 2 per cell on three tasks of one workload; no A or C cells.
- Mid-run digests fired in 4 of 7 runs; whether Claude Code shows `PostToolUse` context to the
  model was not checked separately, only that the hook answered.
- Claude Code subagents share their lead's MCP server, so a subagent can be pushed its own
  session's post (ADR 0029).
- The disk of the benchmark machine was full when the first attempt at the counted runs
  started (it failed in the harness's own check, before any agent ran, at no cost). Old
  benchmark scratch under `/private/tmp/kkvb` (workspaces and homes of earlier labels, whose
  saved results are in `results/`) was removed to make room.
