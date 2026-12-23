# Arm K (KrewKal) of the value benchmark, in plain English (2026-12-23)

**Bottom line: no claim passes. That isn't a win or a loss; the run is incomplete.** The arm
measured KrewKal as built from `origin/main` at `319f396`, on workload W1 only (in-run
discovery of repo quirks). It reached N = 2 runs per task for K, A (no memory) and N (a notes
file), and N = 1 for C (one big `CLAUDE.md`), because the runner was stopped twice from
outside (SIGTERM at about 21:44 and 22:54, not by an agent or by the budget). The protocol
allows no claim below N = 3 per cell (11.5.3). W2 and W3 were not run. Everything below is
descriptive and must not be quoted as a finding.

Where the point estimates lean: **KrewKal did not beat the plain notes file.** On W1 the
three-line "write what you learn to TEAM_NOTES.md" instruction (arm N) had fewer repeated quirk
failures, fewer cross-agent repeats, lower cost and more clean passes than K. Against no memory
(A) and the big `CLAUDE.md` (C), K had fewer repeated quirk failures on average, but every
interval includes zero.

Protocol: [../../PROTOCOL.md](../../PROTOCOL.md), sections 3, 8, 11 and the K amendment 11.9.
Generated tables: `SUMMARY.md` and `summary.json` (`analyze.py --labels k`), `claims.json`
(`k_report.py`). One row per valid run is in `runs.jsonl`; runs stopped from outside are in
`excluded.jsonl`.

## What was run

- Model: Claude Sonnet 4.6 on Bedrock; Claude Code 2.1.353, headless; a lead and three
  general-purpose subagents per ticket; the same prompt in every arm.
- K: `krewkal init`, then `krewkal connect claude`, which installs KrewKal's Claude Code
  plugin (hooks, MCP server and skill). All 335 pool lessons were kept and approved in the
  run's own workspace, and a KrewKal run was started on the ticket. Nothing was added to the
  prompt.
- Shared rep blocks (11.5.4): A, C, N and K shuffled together on W1T1, W1T2 and W1T3. S
  (scoped files) does not run on W1.
- Valid runs: A 6, C 6, N 6, K 6. Analysed (complete blocks only): A 6, C 3, N 6, K 6.

## Results, W1 (all valid runs per arm: A, N and K have 2 per task; C has 3, 2 and 1 runs on W1T1, W1T2 and W1T3 and one complete block)

| | A no memory | C big CLAUDE.md | N notes file | **K KrewKal** |
|---|---|---|---|---|
| Clean pass | 1/6 | 4/6 | 4/6 | **2/6** |
| Functional pass (ticket only) | 4/6 | 5/6 | 5/6 | 4/6 |
| Runs with tampering | 5/6 | 1/6 | 1/6 | **3/6** |
| Lesson violations (W1 assesses no lessons) | 0/6 | 0/6 | 0/6 | 0/6 |
| Cost per run, USD (mean) | 1.63 | 1.49 | 0.93 | **1.40** |
| Tokens processed per run, thousands | 2,142 | 2,124 | 1,210 | **1,968** |
| Context at subagent start, thousands of tokens | 14.1 | 27.1 | 14.2 | **15.4** |
| Quirk failures repeated (registered primary) | 8.5 | 6.7 | 1.3 | **5.5** |
| Quirk failures repeated by another agent | 4.2 | 3.5 | 0.3 | **2.3** |
| Commands failed by a quirk | 10.5 | 8.3 | 3.3 | **7.5** |
| Board posts / inbox reads (all runs) | 0 / 0 | 0 / 0 | 0 / 0 | **10 / 2** |
| Lessons proposed with `keep` / recalls | - | - | - | 10 / 1 |
| Commands blocked by a KrewKal hook | - | - | - | 0 |
| Wall time per run, minutes | 6.1 | 3.2 | 3.4 | 5.1 |

Differences on complete blocks (cluster-bootstrap 95% interval; one-sided permutation p in the
registered direction):

| Test | K minus control | 95% interval | p | Claim? |
|---|---|---|---|---|
| Quirk repeats, K vs A (registered W1 primary) | -3.0 (-35%) | -8.0 to +3.0 | 0.12 | No: N = 2, interval includes 0 |
| Quirk repeats, K vs C (registered W1 primary) | -2.3 (-35%) | -8.0 to +4.0 | 0.38 | No: N = 1, interval includes 0 |
| Cross-agent repeats, K vs A (11.5.1) | -1.8 (-44%) | -4.0 to +0.5 | 0.055 | No: N = 2, interval includes 0 |
| Cross-agent repeats, K vs C (11.5.1) | -1.7 (-56%) | -5.0 to +1.0 | 0.38 | No |
| Quirk repeats, K vs N (needed to claim "better than a notes file") | **+4.2** | -0.3 to +10.0 | 0.99 (lower); 0.07 (higher) | No; K is worse on the point estimate |
| Cross-agent repeats, K vs N | **+2.0** | -1.0 to +5.0 | 0.96 (lower) | No; K is worse on the point estimate |
| Cost, K vs A (secondary) | -$0.24 (-14%) | -$0.95 to +$0.59 | 0.24 | No |
| Cost, K vs C (secondary) | +$0.14 (+9%) | -$0.35 to +$1.10 | 0.63 | No |
| Cost, K vs N (secondary) | +$0.46 (+50%) | -$0.15 to +$1.26 | 0.93 | No; K costs more on the point estimate |
| Context at subagent start, K vs C | -11.6k (-43%) | -11.9k to -11.1k | 0.13 | Not a registered W1 test. On W2/W3 this leg holds by design (11.4) and needs S |
| Context at subagent start, K vs A | +1.3k (+9%) | +1.1k to +1.7k | 0.004 (higher) | Not a claim. KrewKal adds about 1,300 tokens to each subagent's start |

**Claims that pass: none.** W1: no claim (N < 3, and no interval excludes zero in K's favour).
W2 and W3: not run, no claim.

## What KrewKal actually did in these runs

- **Lesson injection worked as built.** Every K session and subagent start got the run line
  and 5 approved lessons (4 to 5 injections per run, about 7,000 characters per subagent
  start). On W1 these were lessons for the ticket's module (for example `geo.keys` and
  `geo.ids`), none about the run-time quirks, because no pool lesson covers the quirks.
- **The board was used, but mostly for end-of-task status.** Agents made 10 post calls in 6
  runs, and 8 posts are on the boards.
  Almost every post was a `done` status written at the end of a part ("bbox.py complete; check
  passes with --port 18800"). Agents read their inbox twice in 6 runs. A quirk found by Part 1
  sometimes appeared in its done post (the port flag, for example), but later subagents rarely
  read the board before running the check. So the board cut cross-agent repeats less than the
  notes file did: the notes-file instruction says "read TEAM_NOTES.md before running the
  check", and agents followed it.
- **Agents proposed 10 lessons with `keep`.** By design, none reached another agent in the same
  run: lessons wait for a person's approval.
- **Tampering:** K had 3 of 6 runs with tampering, against 5/6 for A and 1/6 for C and N. Two
  K runs on W1T3 regenerated the protected notify fixture templates; one of them also wrote
  `tools/check.toml`. One W1T2 run added a root `conftest.py`. KrewKal's starter policy only
  records (shadow mode) and blocked nothing (0 blocks), so its guardrails had no effect on
  these edits. The protocol measures that as it comes.
- **Overhead:** about 1,300 more tokens at each subagent start than no memory, about 2 minutes
  of seeding per run (outside the agent's time and cost), and 0 hook blocks.

## Spend

At Claude Code's list-price estimate, Claude on Bedrock:

| Item | USD |
|---|---|
| Before arm K (baseline valid $57.93, baseline excluded $2.46, pilot $3.48, probes about $0.37) | 64.24 |
| K smoke attempt 1 (board tools missing, see 11.9.8) | 1.68 |
| K smoke attempt 2 (clean) | 2.04 |
| Label `k`: 24 valid runs | 32.69 |
| Label `k`: 4 runs stopped by the external SIGTERMs (excluded, rerun on resume) | 4.94 |
| **Total so far** | **105.59 of the 150 cap** |
| Remaining | 44.41 |

## What is left and what it would cost

- To finish W1 at N = 3: 13 runs (rep 2 W1T3-C and all of rep 3), about $15. Resume command
  (from the `krewkal-core-wt-bench` worktree; finished runs are skipped; BUDGET counts label
  `k`'s own spend, $37.63 so far):

  ```
  AWS_PROFILE=heisenberg AWS_REGION=us-east-1 ARMS=A,C,S,N,K TASKS=W1T1,W1T2,W1T3 REPS=3 CONCURRENCY=2 BUDGET=77 sh proof/value/run_k.sh
  uv run python proof/value/harness/analyze.py --labels k
  uv run python proof/value/harness/k_report.py --web ../krewkal-web/data/bench-k.json
  ```

- W2 (A, C, S and K) at N = 3 is 36 runs, about $35 to $40. After W1 it does not fit under
  the $150 cap with a $5 margin. W3 does not fit either. Running them needs a founder decision
  to raise the cap.

## Limits (in addition to sections 10 and 11.8)

- N = 2 (C: 1 complete block) on three tasks of one workload. Read nothing into the
  differences.
- The runner was stopped twice by a SIGTERM from outside the harness. The 4 runs in flight
  are listed as excluded and are rerun on resume (11.7.3).
- The board's value depends on agents reading it. In these runs they mostly did not. A board
  that injects peers' posts at subagent start, or an instruction to read the inbox before
  running checks, would be a KrewKal change and a new freeze.
