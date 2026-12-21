# Value benchmark 2: shared memory for agent teams

Status: pre-registration. Fixed on 2026-12-21 and committed and pushed before the first
counted run. Any change after that commit is listed under "Deviations" in the results file.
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
that mattered, and K was not better than the static file." The draft line for `FACTS.md`
section 3 is written from the actual result, and the section 4 line "We have no evidence that
KrewKal saves agent time, tokens or cost" stays until a pre-registered result supports
removing it. A KrewKal loss on one workload is not hidden behind a win on another.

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
