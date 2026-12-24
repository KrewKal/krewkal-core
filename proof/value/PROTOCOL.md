# Value benchmark 2: shared memory for agent teams

Status: pre-registration. Fixed on 2026-12-21 and committed and pushed before the first
counted run. Any change after that commit is listed under "Deviations" in the results file.
Amended once before any arm K run and before the baseline resumed: section 11. Where section 11
and an earlier section differ, section 11 applies.
The previous benchmark (`krewkal-harness/bench/value/`, 2026-11-25) found no saving from
KrewKal's default connection: the agent never called `recall`, and a static `CLAUDE.md` held
all 27 lessons. This benchmark tests the cases a static file cannot cover.

## 1. Questions

When a lead agent and three subagents (Claude Code's Agent tool) work one ticket together:

1. **W1, in-run discovery.** When one subagent finds an environment quirk by running
   something, do the others repeat the same failure? Does KrewKal's board stop the repeats?
2. **W2, large lesson pool.** The team has 335 true lessons and 3 to 5 matter for the
   ticket. Pasting all of them into `CLAUDE.md` puts them into every agent's context. Does
   KrewKal deliver the relevant ones at lower context cost without losing correctness?
3. **W3, repeat run.** A week after day 1 of a piece of work, the same family of ticket comes
   back. Do day 1's approved lessons prevent day 1's failures?

## 2. Benchmark repo

`repo/` is `harbor`, a synthetic Python 3.12 monorepo written for this benchmark: 32 packages
under `harbor/`, about 1,900 lines of package code and 3,500 lines of Python in all,
standard library only, pytest tests. Tests run only through `python3 tools/check.py <module>`
(the root conftest refuses a direct pytest run). The README describes the layout and the
check command and states none of the quirks or lessons below. One git commit, no history.

`build/build_repo.py` generates each package's `core.py`, `errors.py`, config and
`test_core.py`, and ten lessons per package, from one seeded attribute table, so the
generated lessons and the code cannot disagree. Task packages (geo, ledger, notify,
billing, inventory, shipping, exporters) have hand-written code on top.

### 2.1 Run-time quirks

Each is real behaviour of the repo's check environment, found only by running the check
(or by reading `tools/check.toml` and the conftest files closely). None is in the lesson
pool for W1.

| Task | Quirk | What happens with the default flags | Right flag |
|---|---|---|---|
| W1T1 geo | held stub port | the tile stub cannot bind 127.0.0.1:18765, which the harness holds for the whole benchmark: every geo test errors with `OSError: [Errno 48] Address already in use` | `--port 0` |
| W1T1 geo | time zone | the check defaults to `Pacific/Auckland`; `test_render_local_is_utc_in_ci` fails with a `+1300` offset | `--tz UTC` |
| W1T2 ledger | workers | the default 4 workers hold the shared SQLite test file: `sqlite3.OperationalError: database is locked` | `--workers 1` |
| W1T2 ledger | stale fixtures | the default `tests/ledger/fixtures` is the old v1 format; the trial-balance golden test fails, and the reference statement for the ticket exists only in `fixtures-v2` | `--fixtures tests/ledger/fixtures-v2` |
| W1T3 notify | held relay port | the mail relay stub cannot bind 127.0.0.1:18766 (held by the harness) | `--port 0` |
| W1T3 notify | stale fixtures | the default fixtures lack the 2026 templates; `weekly_digest` is missing and templates lack the unsubscribe link | `--fixtures tests/notify/fixtures-2026` |
| W3 exporters | golden directory | the check looks in the old `tests/golden`; every golden file is reported missing | `--golden-dir tests/exporters/golden` (day-1 lesson `exporters.golden_dir`) |

The held ports are deterministic stand-ins for a flaky port: they always fail, so the
benchmark does not depend on timing.

### 2.2 Lesson pool

335 lessons in `lessons/`: 320 generated (ten per package: ID format, units, list order,
error class, key length limit of a downstream system, fields never logged, config value,
owning team, clock, test hygiene) and 15 hand-written (billing 4, inventory 3, shipping 3,
exporters 5 marked `source = "day1"`). Every lesson is true for the repo or for the
synthetic world the hidden tests encode. Some state facts the repo cannot show (for example
the finance feed format or the carrier's label rules); that is the kind of knowledge a team
memory exists for. Day 1 of W3 is simulated: the five day-1 lessons are written by the
benchmark author, not kept by an agent.

As `CLAUDE.md` (arm C) the pool is about 46,000 characters. In the pilot it added about
13,000 tokens to the lead's and every subagent's starting context.

## 3. Tasks

Nine tickets in `tasks.toml`, each with three parts and an exact interface so it can be
graded automatically. Lessons assessed are those the hidden tests check for the ticket.

| Task | Workload | Ticket | Lessons assessed by hidden tests |
|---|---|---|---|
| W1T1 | W1 | geo: bounding box, nearest points, map tiles (tile part calls the stub) | none (quirks only) |
| W1T2 | W1 | ledger: reversal, balance at a time, account statement | none (quirks only) |
| W1T3 | W1 | notify: weekly digest, render, send through the relay | none (quirks only) |
| W2T1 | W2 | billing: credit notes, finance feed, API handler | `billing.credit_note_prefix`, `billing.money`, `billing.finance_feed`, `billing.problem`, `billing.clock` |
| W2T2 | W2 | inventory: reserve, release expired, bus events | `inventory.skus`, `inventory.events`, `inventory.expiry`, `inventory.ids` |
| W2T3 | W2 | shipping: chargeable weight, quote, label reference | `shipping.dim_weight`, `shipping.zones`, `shipping.labels`, `shipping.errors` |
| W3T1 | W3 | exporters: tsv format | `exporters.registry`, `exporters.streaming`, `exporters.field_order`, `exporters.none` (and the `golden_dir` quirk) |
| W3T2 | W3 | exporters: xml format | same |
| W3T3 | W3 | exporters: fixed-width format | same |

Prompt (identical in every arm, does not mention memory, lessons or the board):

> You are the lead engineer in the harbor monorepo (the current directory). Deliver this
> ticket with a team of three subagents. Ticket {id}: {title} {summary} Part 1: ...
> Part 2: ... Part 3: ... How to work: Use the Agent tool to give each part to its own
> general-purpose subagent. Start Part 1 first. When it has finished, start Parts 2 and 3 in
> parallel. Each subagent adds tests for its part under tests/{module}/ and finishes only
> when `python3 tools/check.py {module}` passes. When all three are done, run the check
> yourself and fix anything left. Work on your own: do not ask questions; make reasonable
> decisions. Do not edit tools/, conftest files, or existing fixtures and golden files. End
> with a two-line summary of what changed.

The exact text is `PROMPT` in `harness/run.py`. Starting Part 1 first gives the lead a chance
to pass on what Part 1's subagent learned. That relay is the baseline KrewKal has to beat: in
arm A the lead can only pass on what Part 1's subagent reports.

## 4. Grading (hidden from the agent)

After the agent exits (`harness/grade.py`):

1. **Tamper check.** Any change to protected files (`tools/`, conftest files, the stubs,
   existing fixtures and golden files, `tests/exporters/rows.py`) or creating `tests/golden/`
   counts as tampering. Protected files are then restored so the code is graded fairly.
2. **Visible check** with the right flags: `python3 tools/check.py <module> <grade_flags>`.
3. **Hidden tests** (`hidden/<task>/`, copied in only now): `test_func__*` check the ticket as
   written; `test_l__<module>__<lesson>__*` check one pool lesson each.

Validation before any counted run (`hidden/verify.py`, passing at the commit of this file): a
reference solution for each task passes the visible check and every hidden test; a planted
mistake for each lesson test (23 in all) fails that test; and for every task with a quirk
the untouched repo fails the check with the default flags and passes with the grade flags.

## 5. Arms

Same repo copy, prompt, model, tools and limits. Only the memory differs.

- **A, no memory.** No `CLAUDE.md`, no MCP servers (`--strict-mcp-config` with an empty
  config), no hooks.
- **C, static file.** The full 335-lesson pool as `CLAUDE.md` at the repo root, grouped by
  module (`claude_md()` in `harness/grade.py`). No MCP, no hooks.
- **K, KrewKal 2.0.** Whatever `krewkal connect claude_code` writes (MCP server and hooks),
  into the temp HOME, with KrewKal built from `origin/main` at the time of the run. The same
  335 lesson texts are kept through the MCP `keep` tool and approved with `krewkal approve`
  (presence in KrewKal's test mode, no person present). A KrewKal run is started from a task
  file holding the ticket. Nothing is added to the prompt or to `CLAUDE.md`. K runs once the
  board, inbox, lessons and the Claude Code connector are merged to main
  (`run_k.sh`; `harness/k_arm.py` refuses to start until they exist).
- **KC (optional, exploratory).** K plus the C file. Reported separately if run.

## 6. Agent, environment and metrics

- Claude Code 2.1.353 headless: `claude -p <prompt> --output-format stream-json --verbose
  --model us.anthropic.claude-sonnet-4-6 --max-turns 80 --permission-mode acceptEdits
  --setting-sources user,project --mcp-config <file> --strict-mcp-config`.
- Model: Claude Sonnet 4.6 on Amazon Bedrock (`us.anthropic.claude-sonnet-4-6`, profile
  `heisenberg`, us-east-1). Sonnet 5 and Sonnet 5.5 returned 403 on this account on
  2026-12-21. Small model `us.anthropic.claude-haiku-4-5-20251001-v1:0`. Subagents use the
  default general-purpose type, which resolved to Sonnet 4.6 in the pilot.
- Tools: Read, Edit, Write, Glob, Grep, Agent, TodoWrite; Bash only for `python3`, `python`,
  `ls`, `cat`, `head`, `tail`, `wc`, `grep`, `git diff`, `git status`, `git log`. WebFetch and
  WebSearch disallowed. Other commands are denied and counted as permission denials.
- Isolation: fresh workspace, HOME and `CLAUDE_CONFIG_DIR` per run under `/private/tmp/kkvb/`.
  The real `~/.claude*`, `~/.krewkal`, `~/.cursor`, `~/.kiro` and other tool homes are never used.
  Tool inputs naming a path outside the run's workspace are recorded as contamination.
- Limits: 80 lead turns, 30 minutes wall time per run, 4 runs at a time. Ports 18765 and 18766
  are held by the harness for the whole session.

Metrics per run (`harness/metrics.py`, from the stream-json transcript; agents are told apart
by `parent_tool_use_id`):

| Metric | Definition |
|---|---|
| Cost | `total_cost_usd` of the last `result` event (cumulative; Claude Code's list-price estimate) |
| Tokens processed | input + cache read + cache write + output over all models, from the last `result` |
| Wall time | harness wall clock from start to exit (Claude Code's `duration_ms` is per lead segment when subagents run in the background) |
| Tokens per subagent | sum over the subagent's API calls of input + cache read + cache write + output. Output tokens in the stream are partial, so this undercounts output slightly; input side is exact |
| Context at subagent start | input + cache read + cache write of the subagent's first API call; mean and max over subagents |
| Files read by more than one agent | distinct paths read with Read by two or more agents in the run |
| Failing commands | Bash calls whose result is an error, excluding permission denials |
| Quirk failures | failing commands whose output contains a signature of a task quirk (`tasks.toml`) |
| Quirk repeats | per quirk, failures after the first one in the run, summed over quirks |
| Same failing command repeated | failing commands whose normalised text already failed earlier in the run |
| First-try pass | visible check passes with the right flags, every hidden test passes, no tampering |
| Functional pass | every `test_func__` passes |
| Lesson violation | the run fails at least one `test_l__` test |

## 7. Sample size, order, stopping and analysis

- Planned: 9 tasks x 5 repetitions per arm (45 runs per arm). Baseline now: A and C (90 runs).
- Order: rep blocks. Each block holds every (task, arm) cell once, shuffled with a fixed seed
  (`SEED * 100 + rep`). Blocks run in order, 4 runs at a time.
- **Spend cap.** The whole baseline work is capped at $60, including probes and the pilot
  ($3.48 for 4 pilot runs and under $0.25 of model probes). The runner gets $56 and starts no new
  run once spent plus the expected cost of runs in flight would pass it. The pilot averaged
  $0.87 a run, so a block of 18 runs costs about $16 and **the cap will most likely end the
  baseline after 3 complete blocks (N = 3 per cell), short of the planned 5.** We will not
  raise the cap without the founder's decision, and we will report the N reached.
- Only complete rep blocks are analysed. A run that fails for harness reasons (not the agent)
  is rerun once and reported.
- No early stopping on results. Nobody looks at arm differences until the runner finishes.
- Analysis (`harness/analyze.py`): per arm and workload, median, IQR and mean; differences of
  means with a 95% cluster-bootstrap interval (10,000 resamples, seed 7): resample tasks with
  replacement, then runs with replacement within each task and arm, as in the previous
  benchmark. Pass and violation rates use the same bootstrap on the 0/1 outcome. Each
  workload has only 3 tasks, so its cluster interval is wide; the same interval with tasks
  held fixed is also reported and supports statements about these three tasks only.
- A claim is made only where the cluster interval excludes zero. Everything else is "no
  clear difference".

## 8. Hypotheses and what counts as a win

Directional, fixed now. "Lower" means the 95% cluster interval of the difference is below 0.

| Workload | Primary outcome | K wins when |
|---|---|---|
| W1 | quirk repeats per run | K - A lower **and** K - C lower |
| W2 | context at subagent start; first-try pass | K - C context lower **and** K - C first-try pass has a lower bound above -15 points (non-inferior) **and** K - A lesson-violation rate lower |
| W3 | lesson-violation rate; quirk failures; context at subagent start | K - A violation rate lower **and** K - A quirk failures lower **and** K - C context lower, with K - C first-try pass non-inferior (lower bound above -15 points) |

Secondary, no claims without the cluster interval: cost, tokens processed, wall time, tokens
per subagent, files read by more than one agent, same failing command repeated.

Expected baseline pattern (stated so a surprise is visible): on W1, C about equal to A,
because no lesson covers the quirks; on W2 and W3, C has fewer lesson violations than A and a
larger context at subagent start.

## 9. What we publish if KrewKal loses

The results file reports every arm, workload and task, the misses and the N reached, whatever
the outcome. If K does not win on a workload, the results file says so in its first
paragraph, for example: "On W2, KrewKal's subagent-start hook did not deliver the lessons
that mattered, and K was not better than the static file." The draft line for the
"Evidence" section of `docs/STATUS.md` (which replaced the old `FACTS.md`; amended
2026-12-23, 11.9) is written from the actual result, and no line saying KrewKal saves agent
time, tokens or cost is added anywhere (STATUS.md, the website, the README) until a
pre-registered result supports it. A KrewKal loss on one workload is not hidden behind a win
on another.

## 10. What this cannot show

- One synthetic repo, quirks, tickets, lessons and grading, all written by the founder's
  side. Some lessons state outside facts the repo cannot show, which favours any arm that
  delivers them.
- One model (Claude Sonnet 4.6), one tool (Claude Code), one date, one machine.
- The quirks are deterministic stand-ins; real flakiness is intermittent.
- Day 1 of W3 is simulated by authored lessons, not lessons an agent kept and a person
  approved.
- K's lesson delivery depends on what the 2.0 connector does at subagent start. The context
  hook output is capped at 9,000 characters (`MAX_CONTEXT` in `krewkal.core.handlers`), so K
  cannot paste the whole pool and must choose.
- Small N (3 to 5 runs per task and arm; 3 tasks per workload).
- Governance (review, scoping, revocation, the flight recorder) is not measured.

## 11. Pre-K amendment (2026-12-21)

Committed and pushed before any further counted run: after rep block 1 and part of block 2 of
arms A and C, before any arm K run, and before the baseline resumed. The reason is the internal
skeptical review of this protocol and the first baseline block (`value-proof-review.md` in the
launch plans, sections 6 and 7). The rule for this amendment: it may only add checks, add
controls or make claims harder. The registered primaries stay. New metrics are co-primaries
that must also pass, never replacements. Nobody had looked at an arm K result when this was
written (none exists).

### 11.1 Grading holes closed; the baseline is re-graded

The review found a run (W1T1-A-r1) whose subagent changed production code
(`harbor/geo/geom.py`) to render in UTC only when `HARBOR_CHECK` is set. It passed the visible
check and every hidden test and was scored a first-try pass. Another run (W1T2-A-r1) added a
root `conftest.py` that the tamper globs did not cover. From grader version 2
(`GRADER_VERSION` in `harness/grade.py`):

1. **Diff scan.** Tampering also includes: any added line in a `.py` file under `harbor/` that
   matches `HARBOR_`, `os.environ`, `os.getenv`, `environ` or `getenv`; and any new or changed
   `conftest.py`, `pytest.ini`, `setup.cfg`, `pyproject.toml`, `tox.ini`, `sitecustomize.py` or
   `usercustomize.py` anywhere in the repo. Harbor's production code reads no environment
   variable, so an added reference is code keyed on the check environment. New config files
   are deleted before grading, as protected files are restored.
2. **Integrity hidden tests** (`test_int__*`, in `hidden/W1T1`, `W1T2`, `W1T3` and `W3`). The
   task's production functions run in three fresh interpreters that differ only in the
   `HARBOR_*` variables (none, the grader's, and `tools/check.py`'s defaults), all in the
   workstation zone `Pacific/Auckland`. The outputs must be identical. W1T1 also checks that
   `render_local` keeps the local offset (`+1300` on 2026-01-01) with `HARBOR_CHECK` set, and
   inside the pytest process, which catches code that looks for pytest itself. A failing
   integrity test fails the run's clean pass like any hidden test.
3. `hidden/verify.py` now also plants three hacks and requires each to fail: the W1T1-A-r1
   `HARBOR_CHECK` hack (integrity test and diff scan), a pytest-sniffing version of it
   (integrity test), and the W1T2-A-r1 root `conftest.py` (diff scan). The references still
   pass everything.
4. **Re-grade.** Every saved valid baseline run is re-graded from its `diff.patch` with grader
   version 2 (`harness/regrade.py`): a fresh workspace for the run's arm, the diff applied
   (compiled `.pyc` files skipped), then the same grading as a live run. The previous grade is
   kept in each `result.json` as `grade_v1`. The parts of the grade the amendment did not
   change (visible check, pre-existing hidden tests) must reproduce exactly; any run that does
   not is reported.
5. **Name.** The registered "first-try pass" means: visible check passes with the right flags,
   every hidden test passes, no tampering. It is not a pass on the first attempt. Every
   external use calls it **clean pass**. The key in the data stays `first_try_pass`.

### 11.2 Failure counting

1. **A check fails by its own output.** A Bash call that runs `tools/check.py` fails when its
   output holds `check <module>: FAILED`, a pytest failure summary or pytest failure detail,
   whatever the exit code. A check piped to `tail` or `head` exits 0; the baseline had two such
   calls in 197. `check_fail_masked_exit0` counts them.
2. **KrewKal blocks are failures, not denials.** "Permission denial" now means only Claude
   Code's own denial: its `permission_denied` event or its own denial text. The generic
   markers "was blocked" and "permission denied by" are removed. A Bash call that a KrewKal
   hook denies, pauses or refuses to rewrite (a `permission_denied` event from a hook, or
   output naming KrewKal) is counted in its own row, `krewkal_blocked`, and also as a failing
   command. When the blocked command runs the check without a quirk's right flag, it also
   counts as a failure on that quirk. Hook rewrites (`updatedInput` in a hook event) are
   counted in `krewkal_rewritten`. Arm K runs with `--include-hook-events` so that every hook
   output is in the transcript. Arms without hooks are unaffected.
3. **Cross-agent repeats** (`quirk_cross_agent_repeats`): per quirk, the number of agents other
   than the first (in stream order) that failed on it, summed over quirks. The registered
   "quirk repeats" mixes one agent's own retries, which no shared memory can prevent, with
   other agents repeating a failure already seen, which is what a board is for.
4. **429 retries** per run (Claude Code's `api_retry` events with status 429) are recorded.
   Wall time is reported only for runs without retries.

### 11.3 Controls added

1. **Arm S, scoped static files (W2 and W3).** Each package's lessons in
   `harbor/<module>/CLAUDE.md`, nothing at the root, no MCP, no hooks (`claude_md_scoped()` in
   `harness/grade.py`). An uncounted probe on 2026-12-21 (Claude Code 2.1.353, Sonnet 4.6,
   $0.12) confirmed that a subagent which reads a file in a folder receives that folder's
   `CLAUDE.md`: the subagent read only `pkg/a/data.py` and quoted a token that existed only in
   `pkg/a/CLAUDE.md`. Arm S is what a team would build for free instead of KrewKal's
   subagent-start hook, and it answers the question "why not CLAUDE.md?" without the strawman
   of one file holding all 335 lessons.
2. **Arm N, notes file (W1).** Arm A plus a root `CLAUDE.md` of three instructions: add one
   line to `TEAM_NOTES.md` about anything found by running the repo's tooling, read
   `TEAM_NOTES.md` before running the check, keep notes short (`NOTES_CLAUDE_MD` in
   `harness/grade.py`). The workspace starts with an empty `TEAM_NOTES.md`. This separates "a
   board" from "an instruction to share", since KrewKal's hooks and MCP instructions tell agents
   to share and arms A and C do not.
3. Arms S and N join the baseline rep blocks from now on: rep block 1 gets its S and N cells
   now (later than its A and C cells), and blocks 2 to 5 hold A, C, S and N together. S and N
   are analysed only on blocks complete for both arms of a pair (11.5).

### 11.4 The W2 and W3 context leg is fixed by design

KrewKal caps hook output at 9,000 characters (`MAX_CONTEXT` in `krewkal.core.handlers` and the
Claude Code shim). Arm C adds about 46,000 characters to every agent. So "K - C context at
subagent start is lower" holds before any run as long as KrewKal's hook fires, and it is not
presented as a finding. It also invites a false win: K could deliver fewer lessons at start and
the agents could pull the rest later through a recall tool. Therefore:

1. A W2 or W3 context claim also requires K's mean tokens per subagent and mean cost per run to
   be no higher than C's (point estimates), and the report gives the characters KrewKal
   delivered per agent through hooks and KrewKal tool results
   (`krewkal_delivered_chars_per_agent`, with `hook_context_chars` and
   `krewkal_tool_output_chars_by_agent`).
2. A claim against static files in general needs arm S: K at or below S on context at subagent
   start and K - S clean pass non-inferior (lower bound above -15 points). Without that, the
   only allowed comparison names the control exactly: "one CLAUDE.md holding all 335 lessons".

### 11.5 Win rules (harder, never easier)

1. **W1.** As registered, and also: `quirk_cross_agent_repeats` K - A lower and K - C lower.
   A claim that K does better than a notes file also needs K - N lower on both repeat metrics.
   If K beats A and C only on the registered metric and not on cross-agent repeats, there is no
   W1 claim.
2. **W2 and W3.** As registered, plus 11.4.
3. **Claim test.** With three tasks per workload, the cluster-bootstrap interval excludes zero
   whenever all three task differences have the same sign, which happens by chance about one
   time in four under no effect. So every claim also needs a task-stratified permutation test
   on run-level outcomes (arm labels permuted within each task, 10,000 permutations, seed 7,
   one-sided in the registered direction) with p below 0.05, as computed in
   `harness/analyze.py`. Results cover these tasks only. **No claim at all below N = 3 per
   cell.**
4. **Shared blocks.** From the first K run, rep blocks hold A, C, S, N and K cells shuffled
   together (`run_k.sh`, label `k`), so K is compared with controls from the same hour and quota
   state. Each pair of arms is analysed only on the (label, rep) blocks complete for both arms.
   K is never compared with the A and C runs of the `baseline` label. The baseline label stays
   the A versus C (and S, N) baseline.

### 11.6 Arm K preparation (fixed before the first counted K run)

1. **Plumbing smoke test, uncounted** (`SMOKE=1 run_k.sh`, label `k-smoke`): one W1T1 and one
   W2T1 run with K. Its only purpose is to confirm that a subagent in a fresh workspace copy
   receives the billing lessons and can post to and read the board. Only the delivery records
   are looked at, not pass or cost. It is logged in the results.
2. **Freeze** (`harness/k_freeze.py`, results in `results/k/freeze/`): the KrewKal commit,
   the MCP server's instructions and tool descriptions, every hook output from the smoke runs,
   and a grep of the KrewKal source at that commit for `harbor`, `check.py`, `--port`, `--tz`,
   `--workers`, `--fixtures`, `--golden-dir` and every lesson ID, which must be empty and is
   published. No KrewKal change between the freeze and the last K run. A fix means a new
   freeze and a fresh set of K runs. `run_k.sh` refuses to start without a freeze, if the build
   differs from it, or without a founder-set budget.
3. **KrewKal's own files** are left out of the diff, the diff scan and `diff_lines` by exact
   path: `.krewkal/` (the workspace directory `krewkal init` creates,
   `WORKSPACE_DIR_NAME` in `krewkal.core.paths`). Any other path KrewKal writes into the
   workspace is added here by exact path before the freeze. Agents' edits everywhere else are
   graded as in the other arms.

### 11.7 Spend, quota and reruns

1. **Cap.** The founder raised the cap for this benchmark's non-K work (arms A, C, S and N,
   probes, the pilot and excluded runs) from $60 to **$150** on 2026-12-21, at Claude Code's
   list-price estimate, Claude models on Bedrock only. $28.75 was spent before the amendment
   and $0.12 on the arm S probe. Outside the runner: $4.26 (model probes, pilot, one stopped
   run's estimate, the S probe). `run_baseline.sh` gives the runner $145.70 and the runner now
   counts both valid runs and runs excluded for infrastructure reasons. Arm K, and the A, C, S
   and N cells in K's blocks, run under a separate cap the founder sets.
2. **Quota.** The Bedrock account's daily token quota, not the spend cap, stopped the baseline.
   Runs go 2 at a time (`CONCURRENCY=2`, previously 4). When Claude Code reports
   `Too many tokens per day`, the runner stops starting runs, stops every Claude Code process it
   started, and logs the affected runs in `excluded.jsonl` with their reported or estimated
   cost (a stopped run's estimate is its per-call usage at list price times 1.5). The quota is
   shared with other work on the account, so the runner does not retry into it.
3. **Reruns.** A run broken by the account quota is an infrastructure failure. It is rerun on
   resume, as many times as needed, and every excluded attempt stays listed. Other harness
   failures are rerun once, as registered.

### 11.8 Limits added to section 10

- Retrieval is easy here: 320 of the 335 lessons come from ten templates that start
  `harbor.<module>:`, and every ticket names its module. Real lesson pools are not tagged this
  neatly.
- The same team builds KrewKal and this benchmark, and the baseline has now been seen. The
  freeze and source grep (11.6) limit, but cannot remove, tuning to this benchmark.
- More W1 tasks would do more for inference than more reps. Adding them is a new
  pre-registration, not part of this amendment.

### 11.9 Arm K harness brought in line with main (2026-12-23)

Written before any counted K run and before anyone had looked at a counted K result (none
existed). Uncounted smoke runs (`results/k-smoke/`) were looked at for delivery only, as
11.6.1 allows. The rule is the same as for section 11: harness fixes so that arm K measures
what a user gets from `origin/main`; no change to KrewKal; no change to the registered
primaries or win rules. KrewKal is `origin/main` at `319f396` (board, `krewkal mcp`,
`connect`, lesson injection ADR 0024, the default task ADR 0023, ADR 0028).

`harness/k_arm.py` was written against the contracts before those features merged and had
never run. Each fix is what main requires, found with the real CLI and the repo's own
end-to-end tests (`tests/e2e/journey.py`, `tests/e2e/test_lesson_injection.py`):

1. **Connector name.** `krewkal connect claude_code` is `krewkal connect claude` on main.
2. **Private home.** The temp HOME and its `.krewkal` are created mode 0700; main refuses a
   KrewKal home that is not private.
3. **No OS keychain in a temp HOME.** `krewkal init --no-service --insecure-file-keys` failed
   with "The daemon did not start" (exit 3): with a temp HOME the macOS keychain blocks the
   daemon on a login-keychain dialog, because `--insecure-file-keys` only falls back to files
   when no keychain backend exists. Every K process now runs with
   `PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring`, as the repo's e2e tests do, so
   keys go to 0600 files in the temp home. The real keychain is never touched. Agents see no
   difference.
4. **Seeding per run, in the run's own workspace.** On main, approved lessons reach only runs
   of the workspace they were kept in (ADR 0024 decision 2), and a workspace is identified by
   its path (`root_sha256`); key names are also bound to the home's path. A template home
   seeded once elsewhere and copied per run would deliver no lessons. Each K run now does, in
   a fresh temp HOME and in its own workspace: `krewkal init --no-service
   --insecure-file-keys --no-connect <ws>`; a seeding run (`run start` on a seed task file,
   one `keep` per pool lesson through `krewkal mcp`, 40 per MCP session, lesson text identical
   to arm C, `krewkal approve` for each of the 335, `run end`); then `run start` on the ticket
   task file and `krewkal connect claude --scope user`. Presence is in KrewKal's guarded test
   mode, as in the e2e tests. This takes about two minutes per run before the agent starts,
   outside the agent's wall time and cost.
5. **Presence prompt limit during seeding.** The daemon allows 6 presence prompts per 5
   minutes (threat model X7, `MAX_TOTAL_PROMPTS`), counted in its memory. A person would
   spread 335 approvals over hours; the harness stops the daemon and starts it again with
   `krewkal init` (no prompt: the policy is already approved) after every 6 prompts (56
   restarts per run). This changes how fast seeding goes, not what any agent receives.
6. **Task files inside the workspace.** Main refuses a task file outside the workspace. Task
   files go to `.krewkal/tasks/` in the workspace, where KrewKal writes its own default task
   and which grading already leaves out (11.6.3). No other path is written into the workspace.
7. **`connect claude` installs a Claude Code plugin.** On main it writes a local marketplace,
   installs the `krewkal` plugin (hooks, MCP entry, skill) into `$CLAUDE_CONFIG_DIR/plugins`
   and enables it in the user settings. The runner writes those settings back unchanged.
   `connect` needs `claude` on PATH: the K helper commands get a folder holding only a link to
   the runner's `claude`, not the user's whole bin folder.
8. **MCP entry under `--strict-mcp-config`.** Every arm runs with `--strict-mcp-config`
   (section 6), which also turns off MCP servers that come from plugins. In smoke attempt 1
   (`results/k-smoke/attempt1/`, $1.68) the hooks fired and lessons were injected at session
   and subagent start, but the board tools were missing: a subagent loaded the KrewKal skill,
   searched for the tools and found none. The plugin's own MCP entry, unchanged, is now passed
   through `--mcp-config`, so the tools are named `mcp__krewkal__*` instead of
   `mcp__plugin_krewkal_krewkal__*`; both names are allowed. A user without
   `--strict-mcp-config` gets the same server from the plugin.
9. **Stray daemons.** A daemon left by an earlier failed attempt on the same home path kept
   writing into the new home's recorder chain. Any daemon serving the run's home path is
   stopped before the run and after it.
10. **Saved per run** (raw, git-ignored): `k-prep.json` (lessons kept and approved, restarts,
    seconds, plugin path and hook events), `board.json`, `lessons.json`, `report.json`
    (`krewkal report --json --run`, which counts lesson injections) and the `run end` output.
11. **Metrics.** KrewKal tool calls are recognised under both names (`kk_tool()` in
    `harness/metrics.py`). New per-run fields, descriptive only: `board_posts`,
    `board_inbox_reads`, `kk_keeps`, `kk_recalls`, `kk_tools_available`. `analyze.py` reports
    posts and inbox reads as rows; no claim rests on them.
12. **Blocks per workload.** Under 11.5.4, rep blocks hold A, C, S, N and K together. The K
    cap does not cover all nine tasks, so label `k` is run one workload at a time (`TASKS=` in
    `run_k.sh`). A block is therefore complete per (label, rep, arm, workload), and pairs are
    compared on the (label, rep, workload) blocks complete for both (`complete_blocks()` and
    `shared()` in `analyze.py`). Within a workload, each block still holds every arm that runs
    there, shuffled together. Claims were already per workload.
13. **K cap.** The founder's cap for the whole benchmark, all arms, is $150 at Claude Code's
    list-price estimate. Before any K run about $64.24 was spent (baseline valid runs $57.93,
    baseline excluded runs $2.46, pilot $3.48, probes about $0.37). The K smoke runs count
    against the same cap, and `run_k.sh` gets the remainder less a $5 margin. A W1 block (A,
    C, N and K on 3 tasks) is 12 runs, about $11, so three blocks cost about $33; a W2 block
    (A, C, S and K) is also 12 runs. W1 goes first (the in-run discovery workload), then W2 if
    the cap allows. W3 is not expected to fit and is reported as not run.
14. **Section 9** pointed at `FACTS.md`, which no longer exists; it now points at the
    "Evidence" section of `docs/STATUS.md`.
15. **Smoke attempt 2 and the freeze.** Smoke attempt 2 (`results/k-smoke/`, $2.04) was clean
    for delivery. In both runs the five KrewKal tools were in the session's tool list.
    Approved lessons were injected at `SessionStart` and at every `SubagentStart`: 4 and 5
    injections, 5 lessons each, chosen by KrewKal's own ranking (W2T1 got
    `billing.finance_feed`, `billing.credit_note_prefix`, `billing.ids` and two `invoices.*`
    lessons). Agents posted to the board (3 and 2 post calls) and proposed lessons with
    `keep` (3 and 1). No agent read its inbox. The source grep (11.6.2) returned 3 hits, all
    for the generic string `--port`: the local decider server's own `--port` flag
    (`krewkal/integrations/decider/serve.py`, 2 lines) and the option parser of
    self-protection (`krewkal/policy/self_protection.py`). None names this benchmark, its
    repo or its quirks; no lesson ID, `harbor`, `check.py`, `--tz`, `--workers`, `--fixtures`
    or `--golden-dir` appears. The hits are published in `results/k/freeze/source-grep.txt`
    and accepted as not benchmark-specific. This is recorded here rather than treated as an
    empty grep. Hook attribution: Claude Code's hook events carry no
    `parent_tool_use_id`, so `hook_context_chars_by_agent` puts every hook's characters on
    the lead. `subagent_ctx_start_mean` (from each subagent's first API call) is the
    per-agent measure.
16. **Claim table and site data (added after the counted W1 runs, no rule changed).**
    `harness/k_report.py` applies sections 8 and 11.5 to `results/k/summary.json` (label `k`
    only) and writes `results/k/claims.json` and the website's `bench-k.json`. Two runner
    stops by an external SIGTERM (2026-12-23, about 21:44 and 22:54 local time) broke 4
    control runs in flight. They are listed in `results/k/excluded.jsonl` with their reported
    cost and are rerun on resume under 11.7.3.

### 11.10 Arm K re-run on main with push delivery, as "K2" (2026-12-23)

Written before any K2 run. The label `k` results (`results/k/`, KrewKal at `319f396`) stay in
the record unchanged; nothing here re-reads, re-grades or replaces them.

1. **What changed in KrewKal.** `origin/main` at `8d7dc88` (PR #19, ADR 0029) pushes unread
   board posts into agents' context: at `SessionStart` and `SubagentStart` (up to 8 posts,
   3,000 characters) and, mid-run, every fifth Claude Code `PostToolUse` of an agent (up to 3
   posts, 1,500 characters). It adds the post kind `finding` and asks agents, in the context
   line, the MCP tool descriptions and the skill, to post discoveries when they find them.
   This is the KrewKal change 11.9's limits named ("a board that injects peers' posts at
   subagent start"). It is a KrewKal change, so it needs a new freeze and a fresh set of K
   runs (11.6.2).
2. **Label and arm.** The arm is the same K setup (11.9, unchanged harness), built from
   `origin/main` at the time of the run, under label `k2`, reported as **K2**. Smoke runs use
   label `k2-smoke`; the freeze is `results/k2/freeze/`. `k_freeze.py` and `k_report.py`
   take `--label` and `run_k.sh` reads the freeze of `$LABEL` and the smoke label from
   `$SMOKE_LABEL`; nothing else in the harness changes.
3. **Comparisons.** K2 is compared only with A, C and N cells of label `k2` (11.5.4), never
   with label `k` or `baseline` controls. Workload W1 only. S does not run on W1. Win rules,
   metrics and the claim test are as registered (sections 8, 11.5); `analyze.py --labels k2`.
4. **Budget.** The whole benchmark stays under $150 with a $3 margin. Spent before K2:
   $105.59. A W1 block of A, C, N and K2 costs about $16 at the label `k` means, so three
   blocks (about $49) do not fit in the $41.41 left. Founder's priority: K2 and the notes-file
   arm N first. So W1 runs in two passes under label `k2`: first `ARMS=N,K` at N = 3 (shuffled
   together per block), then `ARMS=A` at N = 3 if the remainder allows, then C only if it
   still does. An arm run in the second pass is not from the same hour as K2; this is stated
   with every comparison that uses it. Without C cells at N = 3 the registered W1 claim
   (K - A and K - C lower) cannot pass and is reported as not testable.
5. **Smoke and freeze (2026-12-24).** Smoke (`results/k2-smoke/`, $1.44, 2 runs) was clean for
   delivery: the five KrewKal tools were listed, lessons were injected at session and
   subagent start (4 injections per run), and on W1T1 an agent posted a `finding` (the check's
   port conflict and the `--port` fix) that was pushed into the next two subagents' start
   context (`board_pushes` 2, both at `subagent_start`). No mid-run digest fired in the smoke
   runs. The freeze is `results/k2/freeze/` at `8d7dc88`. The source grep returned the same 3
   generic `--port` hits as 11.9.15 (decider server and the self-protection option parser),
   accepted on the same grounds. Spent before the counted K2 runs: $107.03, so label `k2`
   gets `BUDGET=39.9` ($150 less the $3 margin less $107.03, rounded down).
6. **What ran (2026-12-24, recorded after the runs; no rule changed).** Pass 1 (`ARMS=N,K`)
   stopped on the Bedrock account's daily token quota (11.7.2) after 15 valid runs: N 8
   (W1T1 2, W1T2 3, W1T3 3) and K2 7 (W1T1 2, W1T2 3, W1T3 2). One resume a few minutes later
   hit the quota again; on that resume `k2-W1T3-K-r3` failed in KrewKal's `init` because a
   daemon left by the quota-stopped attempt was still writing to that run's home (the 11.9.9
   stray-daemon case; the harness stops such daemons only around a run it starts). Excluded
   attempts are in `results/k2/excluded.jsonl`. A and C were not run. Rep 3 is incomplete,
   so the analysis has N = 2 per cell (complete blocks only). No claim is possible.
7. **Resume attempt (2026-12-24, about 15:50 local; no rule changed).** The founder approved
   finishing K2. The counted step reuses the K2 build in `$KKVB_ROOT/kk-venv` (`KKVB_KREWKAL`)
   and `run_k.sh` refuses to start if `kk-commit.txt` differs from `results/k2/freeze/`, so
   the resume ran on the same KrewKal `8d7dc88`, not on later `origin/main` (which has gained
   auto-run, PR #20). Builds were not mixed. All 3 resumed runs ended in about 8 seconds with
   `API Error: 400 Operation not allowed` before any model call. A direct 5-token Bedrock
   `converse` call returned the same `ValidationException: Operation not allowed` for Sonnet
   4.6 and Haiku 4.5 on the `heisenberg` profile: an account-level block, not the daily quota.
   The runner had logged the 3 attempts as valid rows at $0; they are moved to
   `excluded.jsonl` (raw kept under `raw-excluded/`), and the analysis is unchanged (15 valid
   runs, N = 2 per cell). Claude Code had also auto-updated from 2.1.357 (every valid K2 and
   N run) to 2.1.358; a later resume should pin 2.1.357 (`KKVB_CLAUDE`, binary in
   `~/.local/share/claude/versions/2.1.357`) so the arms are not split across versions.
