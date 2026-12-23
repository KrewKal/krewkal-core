# Reports, run cost and trials

Contracts: `krewkal.report/1` (schema [`report.schema.json`](report.schema.json)), `krewkal.trial_report/1`, local API methods `usage.report`, `trial.start`, `trial.status`, `trial.end`. Owner: roi (`src/krewkal/roi/`). Status: built and tested on `main`; the shared-memory rows and the board records behind them added 2026-12-22.

These three features answer one question a person asks after installing KrewKal: what did it do for me? The report answers shared memory first (what the agents shared with each other through the board and lessons, and what KrewKal kept out of it), safety second. Each answer comes from the signed flight recorder, so a reader can check every number against the chain with `krewkal verify`.

## 1. What the report reads

`krewkal report` reads `$KREWKAL_HOME/recorder/` directly, like `krewkal verify`, so it works with the daemon stopped. It first runs the verify algorithm ([recorder.md](recorder.md) section 7) over the local chain:

- If verify fails at a sequence number, records from that number on are **not counted**, and the report says how many were left out (`chain.records_excluded`). The headline starts with a warning and the command exits 1.
- Records after the last signed checkpoint are counted and reported as `chain.records_unsigned`. Verify treats them as a gap, not a failure.
- Records are content-free, so the report is too: it holds ids, counts, rule ids, tool names and numbers, never post text, prompts or tool input.

## 2. `krewkal report`

```text
krewkal report [--since 7d|24h|30m|2w|<ISO time>] [--until <ISO time>] [--run <run_id>] [--json]
krewkal report --run <run_id> --summary [--json]
```

Default period: the last 7 days. `--json` prints a `krewkal.report/1` document, which is also what the console shows. Exit codes: 0, 1 when the chain fails verify, 2 for a bad `--since`.

`--since 1d` (or `24h`, `7d`) is the day or week view: besides the sections it prints `RUNS IN THIS PERIOD`, the period's totals (`rollup`: posts shared, inbox reads, lessons offered, approved, injected at session start and recalled, blocks, est. cost) and one row per run (`runs`), each counted from that run's records only. `rollup.repeats_avoided` is always null: a mistake an agent did not repeat leaves no record, so KrewKal counts what it handed out, not what it prevented; `krewkal lookback` ([lookback.md](lookback.md)) shows the repeats that happened before KrewKal ran.

`--run <run_id> --summary` prints the short end-of-run summary instead (`krewkal.run_summary/1`, [surfaces.md](surfaces.md) section 2), counted with the same code: the report's loop is `Collector`, which counts one record at a time, so the daemon can keep the same tally live while a run goes on.

### 2.1 Shared memory

The `memory` object holds plain totals for the period, and the sections in group `memory` (`board`, `withheld`, `secrets`, `lessons`) list the records behind them. Counts only: the records hold no post or lesson text, so neither does the report.

| `memory` field | Counts | Record source |
|---|---|---|
| `posts_shared`, `authors` | posts stored on the board; distinct agents that wrote them | `post.created` (actor) |
| `posts_delivered` | posts delivered with their text to an agent | `post.delivered` with `krewkal.post.withheld` null |
| `readers` | distinct agents that received another agent's post | actor of `post.delivered` with text, when it is not `krewkal.post.author` |
| `inbox_reads` | inbox calls, also those that delivered nothing | `inbox.read` (not `krewkal.inbox.source: push`) |
| `board_pushes` | times KrewKal put unread posts into an agent's context ([mcp-tools.md](mcp-tools.md) section 5.2); the posts count in `posts_delivered` | `inbox.read` with `krewkal.inbox.source: push` |
| `withheld_markers_delivered` | withheld markers delivered in place of a post | `post.delivered` with a `krewkal.post.withheld` reason |
| `posts_withheld`, `withheld_by_reason` | posts withheld from other agents, by reason (`safety_check`, `judge`, ...); item `detail` by stage (`write`, `delivery`) | `post.withheld` (`krewkal.post.withheld`; older records: `krewkal.scan.result`) |
| `secrets_kept_out`, `items_with_secrets` | secrets the secret scan replaced; posts and lessons they were kept out of | `krewkal.scan.secrets_redacted` on `post.created` and `lesson.kept`; on older records, family `secret` in `krewkal.scan.families` counts 1; a `secret_redacted` alert counts only when its post or lesson was not counted already |
| `lessons_proposed`, `lessons_approved`, `lessons_rejected` | lessons agents kept; lessons a person approved or rejected | `lesson.kept`, `lesson.promoted`, `lesson.rejected` |
| `lesson_recalls`, `lesson_injections`, `lessons_handed_out`, `lessons_injected`, `lessons_recalled` | recall calls (also those that matched nothing); context hooks that handed approved lessons to a new session or subagent ([mcp-tools.md](mcp-tools.md) section 5.1); approved lessons handed out with their text by either, then that total split into those given at session start and those given by recall; item `detail` by lesson id | `lesson.recalled` (`krewkal.lesson.ids`, `krewkal.lesson.count`; `krewkal.lesson.source: injection` counts as an injection, anything else as a recall; older records: one per lesson with `krewkal.lesson.id`) |
| `copies_tracked`, `max_copy_depth` | posts that near-copy another agent's post; the longest copy chain | `post.created` with `krewkal.post.copy_of`; a `post_near_duplicate` alert counts only when its post was not counted already |
| `drift_alerts_on_posts` | drift detections raised by a board post | `alert` with `error.type` `drift_alert`, or `shadow_alert` with `krewkal.drift.source`, and `krewkal.drift.source: post` |

The board writes these records as it works ([post.md](post.md) sections 3 and 4, [mcp-tools.md](mcp-tools.md)); attribute names are in [recorder.md](recorder.md) section 2.2. Agents' `run_status` calls are not recorded.

### 2.2 Sections

Each section has a `group` (`memory` or `safety`) and lists items; each item has a plain label, a count and up to 20 `record_ids` (`more` counts the rest). `count` on a section is the number of distinct records, so a call that matched two rules counts once. Sections come in this order: `board`, `withheld`, `secrets`, `lessons` (group `memory`), then `runs`, `drift`, `caps`, `blocked`, `approvals`, `shadow`, `box` (group `safety`).

| Section `id` | Counts | Record source |
|---|---|---|
| `board` | items `shared` (detail by post kind), `inbox_reads`, `pushes` (detail by trigger event), `delivered`, `readers` (the first delivery to each reader), `markers` (detail by reason), `copies` (detail by copy depth) | section 2.1 |
| `drift` | drift detections by rule; `detail` by mode and source (`enforce on posts`, `shadow on writes`) | `alert` with `error.type: drift_alert`, or `shadow_alert` with `krewkal.drift.source` |
| `runs` | runs KrewKal paused, stopped or expired, by reason; person pauses and kills are left out | `run.state_changed` with `krewkal.run.state` in paused, killed, expired and a reason that is not `person_*` |
| `caps` | caps hit, by cap name | `alert` with `error.type: cap_exceeded` and `krewkal.cap.name` |
| `blocked` | tool calls blocked, by category: the built-in rule (plain name), the workspace rule id, or "run state" (paused, stopped, over a cap, past its deadline) when no rule id is recorded; `detail` counts by normalized tool | `decision` with `krewkal.decision.outcome` in deny, guide, confirm |
| `approvals` | calls that waited for a person; grants and refusals | `decision` with outcome confirm; `approval.granted`; `approval.denied` |
| `shadow` | calls a shadow rule would have blocked but that were allowed | `decision` with `krewkal.decision.shadow_outcome` in deny, guide, confirm and an outcome that did not block |
| `withheld` | posts withheld from other agents, by reason | section 2.1 |
| `secrets` | items `posts` and `lessons`: records a secret was kept out of | section 2.1 |
| `lessons` | items `proposed`, `approved`, `rejected`, `recalls`, `injections` | section 2.1 |
| `box` | calls blocked by the Box sandbox, by rule or cause | `box.denied` |

A drift pause is a `run.state_changed` record with reason `drift_threshold` (section `runs`).

### 2.3 Headline

`headline` is a list of plain sentences, one per fact with a nonzero count, shared memory first, for example (from `tests/e2e/test_memory_report.py`, three agents through their own MCP servers):

```text
Agents shared 7 posts on the board (3 authors).
3 agents read other agents' posts: 5 posts delivered in 6 inbox checks.
1 post withheld from other agents (by the safety checks: 1); readers got 2 withheld markers and never the text.
1 secret kept out of 1 post or lesson.
Lessons: 2 proposed by agents, 1 approved and 1 rejected by a person; agents recalled lessons 2 times and got 1 approved lesson.
1 post near-copied another agent's post (longest copy chain: 1).
Drift rules fired 1 time (1 on board posts).
KrewKal blocked 7 tool calls.
Rules in shadow mode would have blocked 3 more calls; they were allowed and recorded.
1 run paused because agents drifted off task.
Caps were hit 1 time.
Estimated spend at list prices: $4.12.
$1.06 of it was spent in 1 run that KrewKal later paused or that hit a cap. That is money already spent, not a saving.
```

With nothing to report it says so. It never says "saved". The text output prints the headline, then the `memory` sections under `SHARED MEMORY` and the `safety` sections under `SAFETY`, each item with its record ids.

## 3. Wording rules

- No sentence claims a saving, an incident avoided or a dollar amount protected. A blocked call is reported as blocked, not as an attack stopped: most blocked calls are an agent doing something the rules do not allow, not an attacker.
- Costs are labelled as estimates at Claude API list prices.
- Every count links to its records.

## 4. Run cost

### 4.1 Where the numbers come from

Claude Code passes `transcript_path` to every hook, and `agent_transcript_path` to `SubagentStop`. On the observe path for `Stop`, `SubagentStop` and `SessionEnd`, the hook shim:

1. Reads the named `*.jsonl` file (regular file, no symlink at the last component, at most 256 MiB) in the tool's own process.
2. Keeps only `message.usage` of `assistant` lines and the model id, once per `message.id` (Claude Code repeats a message's usage on each of its content block lines; the last line wins). Lines with model `<synthetic>` are skipped. For the main session, lines marked `isSidechain: true` are skipped, so subagent usage is counted once, from the subagent's own transcript.
3. Totals tokens per (model, tier). The tier is `long` for a message whose prompt (input plus cache reads plus cache writes) is over 100,000 tokens, else `base`.
4. Calls `usage.report` on the decision socket with the counts and `sha256` of the transcript path. No transcript text leaves the shim. The daemon never opens a path a hook names.

The daemon prices each (model, tier) and writes one `usage.recorded` record per item, with the run and agent found as for a hook call. Attributes: `gen_ai.conversation.id`, `gen_ai.agent.id`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `krewkal.usage.cache_read_tokens`, `krewkal.usage.cache_write_tokens`, `krewkal.usage.cache_write_1h_tokens`, `krewkal.usage.message_count`, `krewkal.usage.tier`, `krewkal.usage.source`, `krewkal.transcript.path_sha256`, `krewkal.cost.usd_micros` (null when the model has no price), `krewkal.cost.price_table`.

Totals are cumulative per transcript, and one session can start before a run or span several runs on the shared recorder. So each `usage.recorded` record counts only the increase since the previous record of the same (transcript, model, tier), wherever that record was (a lower value means the transcript started again and counts in full). A run counts the increases recorded in it; a period counts the increases recorded in it; reporting at every `Stop` never counts twice. Before 2026-12-23 a run counted the transcript's whole total, so a long session's earlier spend was counted again in every run it joined (field report issue 10). The live end-of-run summary keeps each transcript's value from before the run as its baseline, and `report --run <id> --summary` rebuilds it from the whole chain.

Checked once against a live Claude Code 2.1.353 session on Bedrock with a subagent: token counts equal Claude Code's own `modelUsage` in all four categories and the cost is within 1.25 micro-USD of its `total_cost_usd` (`proof/benchmarks/usage-vs-claude-code-darwin.json`). One session is not a measurement of accuracy in general.

Only Claude Code is read at this stage. Codex, Cursor and Kiro do not hand a transcript path to hooks in the same form; their usage is not tracked.

### 4.2 Prices

`src/krewkal/roi/prices.py` holds the Claude API list prices read from the pricing page on 2026-12-21, as integer micro-USD per million tokens (records hold no floats). Cache writes are priced at the 5-minute rate except the part reported as 1-hour writes. Haiku 5.5 uses its higher price in tier `long`.

This is an **estimate, not a bill**. Bedrock and Google Cloud set their own prices; regional endpoints, US-only inference, batch, fast mode and negotiated discounts change the real figure. The report prints the table label it used.

### 4.3 What the report says about cost

- `usage.total`, `usage.runs` (per run) and `usage.agents` (per run and `<tool>/<agent id>`), each with tokens, `cost_usd_micros` and record ids.
- `usage.spent_in_flagged_runs`: what was spent in runs that KrewKal later paused (any reason that is not a person's) or that hit a cap. This is money spent before KrewKal stepped in. It is not a saving, and the report does not estimate what those runs would have cost if they had gone on.

## 5. Trials

```text
krewkal trial start [--days 7]       # needs presence
krewkal trial status
krewkal trial report [--json]
krewkal trial end                    # no presence: it makes rules stricter again
krewkal trial enforce <rule_id>... [--fired]   # needs presence (policy apply)
```

A trial lets a person see what KrewKal would do in their real work before it blocks anything.

**During a trial**, for the workspace it was started in:

- every rule in the approved policy runs in shadow mode, and so does every built-in rule that has a mode (`builtin_modes`): a match is recorded as `krewkal.decision.shadow_outcome` and the call proceeds;
- tool calls are evaluated even when no run is active there, using the workspace's approved policy, so the trial sees everyday work and not only runs;
- every decision carries `krewkal.trial.id`.

**What a trial does not change:** `builtin.self_protection` and `builtin.team_inbox_write` still enforce; paused, killed and expired runs still deny every call; deadlines, caps and kill files still apply. A trial switches off rules, never the stop button.

**Presence.** Starting a trial lowers protection, so `trial.start` runs the human-presence check as a policy change (`policy_apply`, target the workspace hash). Ending a trial early does not need presence. `krewkal trial start` and `krewkal trial enforce` are on the self-protection list of admin commands.

**Records.** `trial.started` (person actor; `krewkal.trial.id`, `krewkal.trial.days`, `krewkal.trial.ends_at`, `krewkal.workspace.sha256`, policy hash and version) and `trial.ended` (`krewkal.trial.end_reason`: `expired`, `person_end` or `enforced`, and `krewkal.trial.rules_enforced` for the last). Both are followed by a signed checkpoint. A trial ends at `ends_at` by itself; the daemon writes `trial.ended` with reason `expired` the next time it checks.

**`krewkal trial report`** reads decision records with the trial's id and lists, per workspace rule that would have blocked: kind, action, the mode it has in the applied policy, the count, tools, runs and record ids. Rules that never fired are listed too. It ends with the one command that enforces the rules that fired. With the daemon stopped, it rebuilds the trial from its `trial.started` and `trial.ended` records and reads the policy file on disk.

**`krewkal trial enforce`** edits `.krewkal/policy.yml` in place, line by line, so comments stay: it sets `mode: enforce` on each chosen rule and raises `policy_version` by one. It parses the result and checks that exactly those changes came out; if not, it changes nothing. It then runs `policy apply` (presence) and ends the trial with reason `enforced`. If the apply fails or is refused, the file is put back as it was.

Default length: 7 days. Allowed: 1 to 30 days. These are starting values, not measured ones.

## 6. Local API

| Method | Who | Params | Result |
|---|---|---|---|
| `usage.report` | shim | `tool` (`claude_code`), `session_id`, `agent_id`, `cwd`, `transcript_sha256`, `truncated`, `models`: 1 to 16 of `{model, tier, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cache_write_1h_tokens, messages}` | `{run_id, recorded: [{model, tier, cost_usd_micros, record_id}]}` |
| `trial.start` | cli | `workspace`, `days` | the trial object |
| `trial.status` | cli, console | `workspace` | `{workspace, trial, policy, policy_version}` |
| `trial.end` | cli, console | `workspace`, `reason` (`person_end` or `enforced`), `rules_enforced` | the trial object |

The trial object: `trial_id` (`trl_` ULID), `workspace_root`, `root_sha256`, `started_at`, `ends_at`, `days`, `policy_sha256`, `policy_version`, `state` (`active`, `ended`), `ended_at`, `end_reason`. It is kept in the store's metadata table under `trial:<root_sha256>`.

## 7. Integration notes

Built as the separate package `krewkal.roi` so the policy, board and connector branches can land without conflicts. Changes outside it are small:

| File | Change |
|---|---|
| `docs/contracts/record.schema.json`, `src/krewkal/recorder/validate.py` | record types `usage.recorded`, `trial.started`, `trial.ended` |
| `docs/contracts/recorder.md` | the attribute names, section 2.2 |
| `src/krewkal/core/ids.py` | id prefix `trl` |
| `src/krewkal/core/recorder_sink.py` | checkpoint after `trial.started` and `trial.ended` |
| `src/krewkal/core/daemon.py` | `ROI_METHODS` in the method table, `ROI_HANDLERS` merged |
| `src/krewkal/core/handlers.py` | `hook.decide` asks `trial_policy` for the policy to evaluate, evaluates rules outside runs when a trial covers the call, and adds `krewkal.trial.id` to the decision record |
| `src/krewkal/policy/self_protection.py` | `trial start` and `trial enforce` are admin commands |
| `src/krewkal/connectors/shim/main.py`, `transcript.py` | usage on the observe path |
| `src/krewkal/cli/commands.py` | `report` and `trial` subcommands |
| `src/krewkal/board/service.py`, `src/krewkal/core/handlers.py` | content-free board records for the shared-memory rows (section 2.1): counts on `post.created`, `post.withheld`, `post.delivered`, `lesson.kept`; `inbox.read` and per-call `lesson.recalled`; the source post on drift alerts |

For the policy integrator: when the shadow built-ins and `path`, `egress` and `drift` rules land, they must read their mode from the policy document the engine is given (`builtin_modes` and each rule's `mode`), not from a copy kept elsewhere, or a trial will not shadow them. `trial.shadow_doc` sets every rule's `mode` to `shadow` and every entry of `SHADOWABLE_BUILTINS` in `builtin_modes` to `shadow`; a new built-in with a mode must be added to that list.

## 8. Acceptance checks

- On a real chain with decisions, pauses, cap alerts, board records and usage records, every section counts the right records and lists their ids (`tests/roi/test_roi_report.py`, `tests/roi/test_roi_memory.py`).
- With the real daemon and three agents posting, reading, keeping and recalling through their own MCP servers, the `memory` numbers equal what the agents received, the chain verifies, and no post or lesson text or secret is in any record or in the report (`tests/e2e/test_memory_report.py`).
- Changing one byte of a record makes the report exclude that record and every later one, and exit 1.
- A transcript reported three times is counted once.
- During a trial, a call that an enforced rule would deny proceeds, carries the trial id and is in `trial report`; self-protection still denies; after `trial end` the rule denies again.
- `trial start` with presence failing changes nothing; `trial enforce` with presence failing leaves the policy file as it was.
- No report or trial output contains a float, a saving claim, or any text from a post, prompt or transcript.
