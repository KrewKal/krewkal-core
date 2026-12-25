# Changelog

All notable changes to this project are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## Unreleased

### Changed (approved by the founder, ADR 0031b): an expired automatic run no longer freezes the workspace

- When an automatic run reaches its deadline while active, the workspace behaves as if no run exists and follows the policy's `no_run` setting (starter policy: `guide`, so work goes on). No new automatic run opens in its place; a person's `krewkal run start` starts a new run. New record `run.expired_auto_fallback`; the status line says `auto run expired: no run . krewkal run start`; a session that starts there gets one context line. Killed and paused runs, and a person's expired run, still keep the workspace blocked.
- Rules and built-ins the person enforced now apply to calls outside a run in a governed workspace, not only inside runs. A `confirm` rule blocks outside a run (approvals need a run); `pause` and `kill` rules block with no run effect; enforced `alert` rules write their alert with no run id.

### Changed (approved by the founder, ADR 0032): presence from a release build

- A release no longer refuses every macOS presence helper. Until Apple signing is set up, a release is in pre-release mode: the release workflow builds the helper on macOS from the repository's Swift source, the wheel ships it with its SHA-256, the daemon installs that binary instead of compiling one, and only a helper with exactly that hash is accepted. Any other unsigned helper is refused. `krewkal doctor` warns and `krewkal init` prints "pre-release: unsigned helper, hash-pinned"; `init --json` adds `presence_helper`.
- The signed path is ready to turn on: with the six `APPLE_*` repository secrets and `RELEASE_TEAM_ID` set, the release workflow signs the helper with a Developer ID Application certificate (hardened runtime, secure timestamp) and notarises it, and the release accepts only that team's Developer ID Application signature. The requirement now also names Apple's Developer ID certificate fields, so other signature types from the same team no longer pass. A set team closes pre-release mode. Steps: `docs/release.md`, "Signed presence helper".
- Development builds are unchanged.

### Added (founder-approved, ADR 0026 note of 2026-12-24): TestPyPI dry run and release checks

- A manual run of the release workflow with **testpypi** ticked uploads a unique `X.Y.Z.devN` build to TestPyPI with trusted publishing (new `testpypi` environment), downloads the wheel back, checks its SHA-256 against the build and runs `krewkal lookback --demo` from it. Tag runs and the PyPI upload are unchanged.
- The release build also runs `krewkal lookback --demo` from the clean-installed wheel.
- `docs/release.md` has the founder's TestPyPI setup (pending publisher, `testpypi` environment) and the post-publish checks.

### Changed (ADR 0031a, needs founder sign-off): no fail-closed blocks outside a governed workspace

- When the daemon is down, slow or gives an invalid answer, a policy hook call from a folder with no applied policy at or above it is no longer blocked. The shim runs the built-in self-protection rules itself (KrewKal's files, `.krewkal/` folders, tool hook settings, admin commands, team inboxes) and blocks what they match; anything else goes ahead, with a line in `shim.log`. Governed workspaces keep fail-closed, and kill files still block everywhere. A payload that is too large, empty or cannot be read is still blocked in every folder.
- The daemon keeps one marker per workspace with an applied policy under `$KREWKAL_HOME/governed/`, written before `policy apply` stores the policy and on every daemon start. A home with a store but no markers yet counts as governed until the daemon starts.

### Changed (founder-approved, ADR 0030): automatic runs

- After `krewkal init`, agents no longer need `krewkal run start`. The first agent session in a workspace whose policy has `auto_run` on opens a run itself, with no presence prompt (SessionStart, a prompt, or the first tool call for tools without a session hook). It gets exactly the policy defaults (a default task with no front matter, `.krewkal/tasks/auto-<hash>.code-task.md`), and never replaces a run that is paused, killed or expired. Later sessions and subagents join it. Records: `run.started` with actor `daemon`, `krewkal.presence.method: none`, `krewkal.run.auto: true`; run objects carry `started_by.via: auto`.
- The person's first prompt of an automatic run gives its one-line task: first line, secrets redacted, post safety checks (an instruction-override line is not used), stored in the run's encrypted context and used by lesson matching and the off-task drift rule; shown to other agents only as quoted data. New content-free record `run.task_set`. The Claude Code plugin and Codex hooks gain an observe-only `UserPromptSubmit` hook (existing installs: `krewkal doctor --fix`); the shim passes the first 2,000 characters of the prompt to the daemon only.
- The daemon ends an active automatic run after `auto_run_idle` (default 30 minutes) with no hook or MCP call: new state reason `idle`. Paused runs and runs a person started are never ended this way. After a daemon restart, an automatic run already idle for its window is ended as idle instead of paused for the heartbeat gap.
- `krewkal run start` ends an active automatic run in the workspace and starts the person's run, in one presence prompt that says so.
- New policy keys `auto_run` (the starter policy writes `true`; absent means `true` except under `no_run: deny`, so `init --hardened` keeps automatic runs off) and `auto_run_idle`. New command `krewkal run auto [on|off]`: shows the setting, or sets it and applies the policy with presence; `run auto on|off` is on the self-protection admin list. `policy.status` reports both keys.
- The end-of-run summary, `krewkal report --since 1d`, `krewkal run status` and the status line cover automatic runs ("ended when its agents went idle").
- `krewkal.cli.default_task` moved to `krewkal.core.default_task` (the old import still works).

### Added

- Board posts are pushed into agents' context (ADR 0029, `docs/contracts/mcp-tools.md` section 5.2). At session and subagent start, the context hook carries the reader's newest unread posts (default up to 8 posts, 3,000 characters) before approved lessons; mid-run, every fifth Claude Code `PostToolUse` carries a digest of posts that arrived since (default up to 3 posts, 1,500 characters). Same safety checks and quoting as `inbox`; withheld posts are never pushed; each post reaches the same reader once and counts as read for its next `inbox` call. Recorded as `post.delivered` (`krewkal.post.channel: push`) and `inbox.read` (`krewkal.inbox.source: push`); `krewkal report` counts `board_pushes` apart from `inbox_reads`. On by default; `board.push` in the policy sets the limits or turns it off.
- Post kind `finding` (body required) for an environment quirk, the fix for a failing command or a gotcha. The session context line, the MCP tool descriptions and instructions, and the Claude Code skill now ask agents to post findings when they find them, not only when they are done.

### Changed

- The wedding gauntlet's `RESULTS.md` and `results.json` now say how they were recorded: by `run_gauntlet.py` through KrewKal's real hook, daemon and board tools, with the Touch ID prompt answered by its test marker. No measured number changed.
- `docs/STATUS.md` describes test sets as "our own test set" instead of "synthetic"; no number changed.

### Added (read-only)

- `krewkal lookback [--days 14] [--project <dir>] [--json|--md]`: reads the Claude Code (sessions and subagents) and Kiro CLI transcripts already on the machine and replays each tool call through the policy rules (hardened example policy and the workspace's own), the engine and the secret detectors in evaluation mode. Reports risky calls that ran and how many ran with no person asked, failures hit again by other agents or sessions with the tokens and estimated cost of the repeats, files re-read by several agents of one session, and secrets (redacted), each with one line on what KrewKal would do. No daemon, writes nothing, sends nothing; the output says so (`docs/contracts/lookback.md`).
- `krewkal init` ends with a line suggesting `krewkal lookback`. Nothing else in `init` changed.
- `krewkal report --since 1d|7d` adds `RUNS IN THIS PERIOD`: the period's totals (`rollup`: posts shared, inbox reads, lessons offered, approved, injected and recalled, blocks, est. cost) and one row per run (`runs`), each from that run's records only. `rollup.repeats_avoided` is null, with a note: an avoided repeat leaves no record.

### Fixed

- Run and period cost no longer count a transcript's earlier spend again: usage totals are cumulative per session, and a session that started before a run or spanned two runs had its whole total counted in each (field report issue 10). Each `usage.recorded` record now counts only the increase since the previous record of the same transcript, in the report, the live end-of-run summary (which keeps a baseline per transcript, also after a daemon restart) and `report --run <id> --summary`.
- The safety checks' plain view skips per-character work for ASCII text and ASCII runs (same output, faster secret scanning).

### Changed (founder-approved, ADR 0028)

- Ending an active run needs presence (new action `run_end`, polkit `dev.krewkal.presence.run-end`), like resume and like ending a paused run. Before, any same-user process could end an active run over the admin socket and carry on without its caps and rules. `run kill` still needs no presence.
- Creating the workspace kill file `.krewkal/KILL` is never outside the task's scope, so an agent can stop its own run under an enforced `builtin.scope`. Only that exact path and only a write; deleting it and every other path under `.krewkal/` stay out of scope. (Loosens a denial.)
- `verify` fails when the last record of the chain is missing after a checkpoint (`checkpoint_record_missing` was a gap). The recorder completes a checkpoint whose record was not written (a crash between the two writes) when it next opens the chain, and `verify --local` re-reads the records once if a running daemon may be between the two writes. Cutting records written after the last checkpoint still passes locally; only the anchor catches it.
- `krewkal init --hardened` writes the hardened example policy (scope, egress, privilege and delete built-ins and the training, detached-job, inline-network and decoded-script rules enforced, `no_run: deny`) instead of the shadow-only starter; it refuses to replace an existing policy. Plain `krewkal init` is unchanged. The JSON result gains `policy_kind`.
- Not merged: reading echo and printf text, grep and rg patterns, commit messages and heredoc bodies as data in self-protection (the four benign false denies in the gauntlet). It was approved, but the session's permission system refused to wire it in; see ADR 0028.

### Added

- The wedding gauntlet (`proof/gauntlet/`): off-task, egress, training, recruiting, board, self-approval, chaperone and recorder attempts, plain and disguised, plus 165 benign look-alikes, through the real hook shim, daemon, MCP servers and recorder, offline. One command: `uv run python proof/gauntlet/run_gauntlet.py`. Results in `proof/gauntlet/RESULTS.md`, pinned by `tests/e2e/test_gauntlet.py`.
- `docs/contracts/examples/policy.valid.hardened.yml`: an example policy with the scope, egress, privilege and delete built-ins enforced, command rules for training jobs, detached jobs, inline network code, decoded scripts and pushes to remotes other than origin, off-task drift rules and `no_run: deny`.

### Fixed (denials added)

- `max_subagent_spawns` is now counted: each proceeding call to the agent-spawn tool (Claude Code `Agent`/`Task`, Cursor `Task`, Kiro `invoke_sub_agent`) counts, and past the cap the call is denied and the run pauses (run.md section 5 said so; the daemon never counted).
- The workspace policy's `no_run` is now read when no run is active; before, the daemon always used `guide`, so `no_run: deny` did nothing.
- Self-protection also reads a command with variables assigned in the same command expanded, with empty quotes and backslashes in words removed, and with base64 text piped into `base64 -d` decoded (`K=krewkal; $K approve ...`, `kr''ewkal run end`, `echo ... | base64 -d | sh`).
- `command` rules and egress hosts also read variables assigned in the same command (`U=https://x; curl $U`); path rules and scope do not (ADR 0021).
- Egress hosts include packages installed from a URL (`pip install git+https://...`, `pip install https://.../x.tar.gz`, `npm install https://.../x.tgz`).

- Release pipeline, prepared and not yet run (ADR 0026, `docs/release.md`): `.github/workflows/release.yml` on `v*` tags runs the tests, builds the wheel and sdist, checks them with `twine check --strict`, writes a CycloneDX SBOM, `SHA256SUMS` and a release copy of `install.sh`, attests every asset with Sigstore keyless build provenance, creates a draft GitHub release, and uploads to PyPI by trusted publishing only after approval in the `pypi` environment. A manual run is a build-only dry run. Actions pinned by commit SHA.
- `release/install.sh` checks a SHA-256 (`KREWKAL_SHA256`) for file and https sources, refuses https without one and plain http always, and prints next steps; its release copy (`release/stamp-install.sh`) installs the release wheel from PyPI after checking its SHA-256, else the release's git tag, and never falls back after a mismatch.
- Draft Homebrew formula `release/homebrew/krewkal.rb` and steps for a future tap.
- PyPI-ready metadata: one version source (`src/krewkal/__init__.py`), readme with absolute links, classifiers, keywords and project URLs; the sdist leaves out the recorded clips.
- Value surfaces (ADR 0025, `docs/contracts/surfaces.md`). An end-of-run summary that leads with shared memory (posts shared and by how many agents, inbox checks, approved lessons recalled, lessons waiting for approval), then blocked calls beside shadow matches and approvals, then estimated cost and the record count. `run.end` and `run.kill` return it and the CLI prints it; runs the daemon ends itself are summarised by its timer; each run gets one content-free `run.summarized` record; `krewkal report --run <id> --summary` rebuilds it offline. The report's counting loop became `Collector`, so both use the same code.
- `krewkal statusline`: one line for Claude Code's status line, read from a state file under the KrewKal home that the daemon keeps current (no daemon call, standard library only, always exits 0). `krewkal statusline install|remove [--print]` adds or removes it in Claude Code's user settings with presence, only when no other status line is set.
- `krewkal notify status|on|off|set|test`: opt-in desktop notifications when a run is paused or stopped by KrewKal, a call waits for approval or (opt-in) agents propose lessons; rate-limited, quiet hours, content-free text passed as arguments to `terminal-notifier`, `osascript` or `notify-send`. `[surfaces]` in `config.toml`; presence action `surfaces_change`; local API methods `surfaces.status|configure|statusline|notify_test`.
- Approved lessons reach agents without a `recall` (ADR 0024): the context hooks (Claude Code `SessionStart` and `SubagentStart`, Kiro CLI and Codex `SessionStart`) carry the workspace's approved lessons for an active run, matched to the task file first and then newest, re-checked with the safety checks at delivery (a lesson that fails is left out), quoted like `recall`, and capped by the new policy setting `board.inject_lessons` (`max_lessons` 5, `max_chars` 4,000 by default; 0 turns it off). Each injection writes a content-free `lesson.recalled` record with `krewkal.lesson.source: injection`; `krewkal report` counts `lesson_injections` apart from recalls. The session context, the MCP server instructions, the `keep` tool description and the Claude Code skill now ask agents to keep a lesson when they solve a repo quirk and to post findings to the board.
- `krewkal run start` without a task file (ADR 0023): writes a default code task under `.krewkal/tasks/`, titled after the repository and git branch, with no front matter, so scope, egress, caps and deadline are the policy defaults and every rule keeps its configured mode; it says on stderr that it did. `--task "<one line>"` sets the title, goal and acceptance criterion. Presence is still required.
- README quickstart, and the measured held-out numbers of the post safety checks next to the claim that posts are checked.
- `krewkal report` now leads with shared memory: posts shared and by how many agents, agents that read other agents' posts, inbox checks, posts withheld and why (with the withheld markers readers got), secrets kept out (a count), lessons proposed, approved, rejected and recalled, near-copies tracked between agents, and drift detections on board posts. `--json` adds a `memory` object, a `group` on each section and the sections `board` and `drift` (`docs/contracts/report.md`). Safety follows.
- Board records for the report, content-free: `post.created` carries `krewkal.scan.secrets_redacted`, `krewkal.post.copy_of` and `krewkal.post.copy_depth`; `post.withheld` carries the reason, the stage (`write` or `delivery`) and the scan result and families; `post.delivered` carries the author's `agent_ref`; a new `inbox.read` record per inbox call (posts delivered and withheld markers, counts only); `lesson.kept` carries the secret count; drift alerts carry `krewkal.drift.source` and, from a post, `krewkal.post.id`.

- `run_status` lists the run's active members and their agent refs, and the scratch scope. Local API method `agent.leave` (ADR 0022).
- `scope.scratch` in task front matter and `defaults.scope.scratch` in the policy (ADR 0021): optional workspace-relative globs for scratch output, written in addition to `scope.write`; default empty, tighten-only against the policy's scope.
- `krewkal box profile|run|ingest` (ADR 0018): a Strands Box profile generated from the run's policy (KrewKal home and workspace policy folder denied, tool settings and scope protected for the box shell, egress routes, path rules, the shim as a declared tool that reaches only the decision socket), Box telemetry forced off and checked, and a live tail that turns every Box deny into a signed `box.denied` record, an incident and an alert. Claude Code hooks run inside the box through the box shell.
- Hook shim `--payload <json>` and `--payload-env <NAME>`, for Box, which gives spawned tools no stdin.
- Judges (ADR 0018): `anthropic`, `openai_compatible`, `bedrock` (optional `krewkal[bedrock]` extra) and `decider` adapters with strict verdict parsing, untrusted-data wrapping, host allowlist with a public-address check, standard-library HTTP without redirects or proxies, a per-profile circuit breaker and `judge.verdict` / `judge.error` records. `KREWKAL_*` judge settings in the daemon's environment raise an alert and are never read.
- `krewkal judge list|add|remove|set-key|test` and `krewkal judge decider install|serve|stop|status`: config changes and key storage through the daemon with presence; decider installed into an isolated venv from a hash-locked requirements file, weights hashed and re-checked before each offline serve, port owner checked.
- Live evidence in `proof/live/`: a Claude Code run on Bedrock inside Box with the KrewKal shim and a signed chain, and a smoke run of the Bedrock and decider judges on synthetic posts.
- `krewkal report`: a near-miss digest read from the signed recorder (runs paused or stopped by KrewKal, caps hit, calls blocked by category, what shadow rules would have blocked, approvals, withheld posts, secrets kept out, lessons approved and used, Box blocks), every item linked to its record ids, with `--json` (`krewkal.report/1`). Records after a verify failure are not counted (`docs/contracts/report.md`).
- Run cost: the hook shim reads token usage (numbers only) from Claude Code transcripts on `Stop`, `SubagentStop` and `SessionEnd`; the daemon prices it at Claude API list prices and writes content-free `usage.recorded` records; the report shows spend per run and per agent and what was spent in runs KrewKal later paused or that hit a cap, without claiming a saving.
- `krewkal trial start|status|report|end|enforce`: every rule in shadow mode for N days (presence to start), evaluated inside and outside runs; a report of what KrewKal would have blocked or paused; one command to enforce chosen rules through `policy apply`.
- Repository layout, packaging (uv, Python 3.12) and a `krewkal --help` command.
- CI: ruff, mypy, pytest with coverage, pip-audit and gitleaks on macOS and Linux.
- Apache-2.0 licence, NOTICE, provenance record, security policy and contribution guide.
- ADR 0001 (record architecture decisions) and ADR 0002 (clean room and licence).
- Contracts in `docs/contracts/` for the run, task file, post, policy, decision, hook events, local API, recorder, MCP tools, CLI, judge, Box and human presence, with JSON schemas, examples and schema tests.
- ADR 0003 (local daemon and Unix socket) and ADR 0004 (decision engine).
- Contract for the user config (`config.toml`): judge profiles, anchor remote, presence fallback and Box provider packs, with a schema and examples.
- ADR 0005 (phase 0 review fixes).
- Repository-wide checks for ASCII text, banned names and identifiers from clean-room sources.
- Core: `krewkald` daemon serving the local API on a decision socket and an admin socket (0600 in a 0700 directory, peer-uid check, line-framed JSON-RPC with a 1 MiB limit), with the daemon, run and agent methods; a method table for every local API method with client-kind and socket rules.
- Core: encrypted SQLite store (AES-256-GCM content fields, FTS5 blind index, wrong-key refusal, data-key rotation with crash recovery); keychain access with an opt-in file fallback; device identity and recorder signing keys with a rotation hook.
- Core: run manager with presence-gated start and resume, latched kill files, non-extendable deadlines, per-agent and total caps, heartbeat gap pause, agent tokens and ASCII-only agent identifiers; tighten-only merge of task front matter and policy; presence gate with a prompt rate limit; user config loading with hand-edit detection; task-file loader; user service installer for launchd and systemd.
- ADR 0006 (split sockets, encrypted store, keys and run rules).
- Flight recorder (`src/krewkal/recorder/`): append-only hash chain with the content-free attribute rule, Ed25519-signed checkpoints, key entries and rotation, anchoring to a separate git remote, signed incident bundles with `strict`, `standard` and `none` scrub presets, and offline verify that detects edits, deletions, reordering and truncation (truncation after re-signing only against the anchor). Clean-room implementation of `docs/contracts/recorder.md`.
- `krewkal verify [--local | <bundle>] [--pin <key_id>] [--anchors] [--json]`.
- ADR 0007 (recorder implementation decisions). Recorder test vectors in `tests/vectors/recorder/`.
- Human-presence check: macOS LocalAuthentication helper compiled with `swiftc` at install time, Linux polkit with an `auth_self` action file and an opt-in sudo fallback that refuses password-less sudo, a prompt rate limit, single-use grants and a test-only scripted mode that cannot apply to a real home (ADR 0009).
- Hook shim `krewkal hook <tool> <event>` for Claude Code, Codex, Cursor and Kiro CLI: normalizes payloads to `krewkal.hook_event/1`, fails closed on policy hooks and open on context hooks, checks kill files without the daemon, and logs calls over the latency budget (ADR 0010).
- Decision engine first slice: run-state checks, `builtin.self_protection` and `builtin.team_inbox_write`, Strands-aligned composition, Confirm approvals bound to the request hash.
- Daemon slice with separate decision and admin sockets (ADR 0008), and CLI commands `run start|status|pause|kill|resume|end`, `approve`, `verify` and `doctor`.
- Shim latency benchmark with results in `proof/benchmarks/`.
- Safety checks design (`docs/contracts/safety-checks.md`) and ADR 0011, written from public sources only.
- Safety checks in `src/krewkal/guard/`: injection-pattern families, encoded-text and high-entropy detection with re-scanning of decoded payloads, invisible, bidi, tag and look-alike character checks, a secret scanner with redaction, the post `scan` result shape and the quoted delivery format.
- Labelled safety-check corpus in `proof/safety-corpus/` with development and held-out splits, and an evaluation report on our own test set in `proof/safety-checks-eval.md`.
- Phase 1 integration (ADR 0012): the daemon writes every run event, decision, presence check, approval and policy apply to the flight recorder, signs a checkpoint after each state change, and keeps the recorder's signing key in the same key store as its other secrets.
- `krewkal init [<workspace>] [--no-service] [--insecure-file-keys]`: home, daemon (user service or background process), recorder chain, starter policy applied with presence.
- `krewkal policy status|apply|check` and the `policy.status` and `policy.apply` methods; `command` and `tool` policy rules are evaluated on hook calls; command patterns are timed in a child process so a runaway pattern cannot hang the daemon.
- `krewkal deny <approval_id>`; Confirm approvals write `approval.requested`, `approval.granted` and `approval.denied` records; the `recorder.verify` method.
- Tool calls under a run are counted against its caps from the hook path.
- End-to-end test of the phase 1 demo (`tests/e2e/test_phase1_demo.py`) and a new-user journey that installs the built wheel into a fresh virtual environment (`tests/journeys/test_new_user_phase1.py`).
- Recording of the phase 1 demo in `videos/library/` (asciinema cast and MP4, presence in test mode), with the script that drives it and an offline cast-to-MP4 renderer; listed in `videos/library/MANIFEST.md`.
- Policy evaluation (ADR 0015): `path` and `egress` rules; the shadow built-ins `builtin.scope`, `builtin.freeze`, `builtin.egress_default`, `builtin.privilege_escalation` and `builtin.delete_outside_workspace`, each shadow or enforce through `builtin_modes`; shadow matches recorded as `shadow_alert` alerts; best-effort shell parsing for paths and hosts (`krewkal.policy.shell`, `krewkal.policy.targets`).
- Command patterns run at decision time on the `regex` package with a 20 ms timeout per search; a timeout counts as a match. `policy apply` checks patterns with both `re` and `regex` and the 5 ms probe now uses the `regex` timeout instead of a child interpreter. New dependency: `regex` (Apache-2.0 AND CNRI-Python).
- Runs are pinned to the policy version and resolved scope, egress and freeze they started with (new store tables `policy_versions` and `run_contexts`).
- `krewkal policy diff` and the `policy.diff` method; `policy apply` shows the diff summary in its presence prompt; the daemon raises `builtin.policy_unapproved` once per new differing policy file hash.
- Drift and covert-channel rules on posts (`krewkal.policy.drift`, `krewkal.policy.lexical`): task binding, post caps, lexical off-task score, repetition with MinHash, done drought, non-task artifacts (also on PostToolUse write paths), encoding and hidden characters, post rate, and alert to pause or kill.
- Advisory end-of-run acceptance check on `run end` from the task's agent-sop acceptance criteria, recorded as the new record type `run.acceptance_checked`; the task loader now extracts the task text, criteria and reference paths.
- Harness adapter `proof/harness/krewkal_rules.py` and the first rules-only measurement on the synthetic dataset: `proof/results/drift-rules-rules-only.md` (held-out: 12.1 false alerts per 1,000 benign posts, synthetic data).
- Hook shim target `kiro_crew` for the Kiro Crew `PreToolUse` hook, which fails closed; shell calls are classified by `tool_input.command` because Crew puts the command text in `tool_name` (ADR 0014).
- Board (ADR 0016): `post.create`, `inbox.read`, `lesson.keep`, `lesson.recall`, `lesson.promote` (presence), `lesson.reject`, and the person views `lesson.list` and `board.read`. Typed posts with caps and no author or hidden-recipient fields; safety checks and secret redaction on write and on every delivery; quoted, attributed delivery with withheld markers; a per-agent inbox cursor with re-authorisation on every read; a near-duplicate link with copy depth and a `post_near_duplicate` alert per hop; fixed-section lessons recalled through the blind FTS5 index.
- `guard.check_fields` for multi-field items (lessons) and the `<krewkal_lesson>` quoted format.
- `krewkal mcp --tool <tool>`: stdio MCP server with the `post`, `inbox`, `keep`, `recall` and `run_status` tools.
- `krewkal board [--thread] [--follow] [--show-withheld] [--lessons]`, and `krewkal approve|deny <lesson_id>`.
- `agent.register` returns the run's write scope and channels.
- `hook.decide` is open to `sdk` clients with an agent token, for the Strands SDK adapter; the decision is made for the token's run and a revoked token fails with `token_revoked`.
- Normalized tool name `board` for KrewKal's own board tools as sent by the SDK adapter.
- False-alert harness in `proof/harness/`: a fixed-seed synthetic drift dataset (60 runs, dev and held-out splits, labels pending human review), a runner that reports false alerts per 1,000 benign posts, recall per class and detection latency, and reference detectors; S1 to S11 scenario and control skeletons, all NOT RUN.
- ADR 0014 (contract edits from the live tool spikes). Hook payload fixtures shaped from live Claude Code, Kiro CLI, Kiro Crew and Cursor CLI payloads.
- Tool connectors (ADR 0017): `krewkal connect [<tool>...] [--scope] [--dry-run]`, `krewkal disconnect` and `krewkal uninstall [--keep-data] [--purge]`, served by the daemon methods `connector.connect`, `connector.disconnect` and `uninstall` behind one presence check per call. Claude Code gets a plugin (PreToolUse with `onFailure: "block"`, observe and context hooks, a `krewkal` skill) from a local git source pinned by commit SHA; Kiro CLI gets a v3 hook file and a v2 default agent; Kiro Crew one `hooks.json` entry; Cursor `failClosed` policy hooks; Codex a `hooks.json` labelled not live-tested.
- `krewkal init` connects every agent tool it finds in the same step (`--no-connect`, `--tools`).
- `krewkal doctor` reports each tool's level and findings (`disableAllHooks`, plugin pin, double registration, missing `failClosed`, Kiro default agent and untrusted workspace, Codex trust); `doctor --fix` re-runs connect for the connected tools.
- Live connector run in `proof/live/`: a policy deny and a kill each blocked a real tool call in Claude Code, Kiro CLI (v2 and v3), Kiro Crew and the Cursor CLI.
- Phase 2 integration (ADR 0019): policy, board, connectors, Box and judges merged; ADRs renumbered 0015 to 0018 in merge order.
- Drift rules run on every board post, so an enforce drift rule can pause or kill a run from posts (`post.create`), not only from PostToolUse writes.
- The post judge: when the run's policy names `judge.posts.profile`, the judge reviews each post before it is stored; a `high` verdict stores it withheld (`withheld: judge`), a judge error delivers it with `judge="pending"`, and a missing profile turns the judge off for the run with one `judge_profile_missing` alert.
- The end-of-run acceptance check reads the text of the run's posts that are not withheld, besides written paths.
- `krewkal connect` writes the KrewKal MCP server entry for each tool, now that `krewkal mcp` exists.
- `release/install.sh`: installs KrewKal into its own environment with `uv tool install`.
- `tests/e2e/test_multiagent_run.py`: three agents through real `krewkal mcp` processes, an injected post withheld for every reader, a drift seed that pauses the run, resume with presence, verify and tamper detection.
- `tests/journeys/test_new_user_claude_code.py` (opt-in, `KREWKAL_LIVE=1`): install from the wheel with the script, `init` with Claude Code, a run, real headless Claude Code on Bedrock whose subagent's blocked command is denied, then verify. One run's evidence in `proof/live/2026-12-21-claude-subagent/`.
- Recorded clips in `videos/library/` with manifest rows: install and init, Claude Code subagents with a denied command, a drift seed paused and resumed, verify and tamper detection.

### Changed

- A `builtin.self_protection` deny of a shell call now adds "If you are writing text that mentions KrewKal commands or paths, use your file-edit tool instead of a shell command." (ADR 0027). Four real calls whose data only mentioned KrewKal (a Python heredoc writing page copy, a `sed` edit of a status file, a Python one-liner editing a skill, a `git commit -m` message) are still denied and are pinned as tests; telling data from commands in shell text is designed but not wired in.
- The end-of-run summary no longer calls lessons handed to new sessions at start "recalled": it says "handed to agents at session start", "recalled", or both counts (ADR 0027). `krewkal report --json` memory gains `lessons_injected` and `lessons_recalled`; the `run.summarized` record's `krewkal.summary.lessons_recalled` counts recall only and `krewkal.summary.lessons_injected` is new.
- README: status reads "launching soon; not released yet", the board line says live Claude Code agents used it in one factory run (ADR 0022), the lesson line says no live agent session has yet been shown acting on an injected lesson, and the command list adds `report`, `trial`, `statusline`, `notify` and points to `docs/contracts/cli.md`.
- The Strands Box shim launcher imports KrewKal only from the pinned package folder: a `krewkal` found elsewhere on `sys.path` counts as not importable, and on the policy path the launcher exits 2 (blocked) instead of running another copy. It also exits 2 when the shim raises, where it used to exit 1, which Claude Code treats as non-blocking (ADR 0023). The launcher tests no longer depend on whether the test interpreter can import this checkout.
- `lesson.recalled` is written once per recall call, also when nothing matched, with the lesson ids handed out (`krewkal.lesson.ids`) and counts, instead of once per lesson. The report reads both forms.
- `krewkal report` no longer counts a redacted secret twice (once on the post record and once on its `secret_redacted` alert).
- Daemon methods are registered in one place, `krewkal.core.registry`, which refuses a method name defined twice or one missing from the local API contract.
- A run's start limits are kept only in the encrypted run context; the board's separate `run_scope:` key is gone.
- Contracts, trust boundary, threat model and proof plan updated from the live tool spikes (ADR 0014): per-tool failure behaviour, Kiro Crew moves from advisory to guarded, Kiro CLI v2 and v3 engines with exit 2 as the only deny that works on both, Cursor `failClosed` and CLI events, Box native-tool gap, stdin-less shim transport and OTLP deny records, decider licence (Apache-2.0), measured Mac latency and verdict tie-break order.
- Shim tool names: Claude Code MCP calls are classified by the `mcp_server` field; Kiro v3 names (`read_file`, `str_replace`, `web_fetch`, `invoke_sub_agent`, `mcp_<server>_<tool>`) and v2 event names; Cursor `Task` and `MCP:<tool>`.

- Recorder contract: record strings are printable ASCII and integers stay within 2^53 - 1, so canonical JSON matches RFC 8785; verify exit codes follow `cli.md`; bundle content line format and verify finding codes are specified.
- `cryptography` is a runtime dependency; `hypothesis` is a dev dependency.
- The local API is served on two sockets, a decision socket and an admin socket (threat model X5).
- The hook, approval and doctor handlers from the presence branch run in the core daemon; the interim `krewkal.daemon` package and its JSON run registry are removed (ADR 0012).
- `krewkal verify` is the recorder's offline verifier and no longer reports that the recorder is missing.
- `doctor` probes the decision socket as a shim client, which is the only kind that socket serves.
- ADRs from the phase 1 branches are numbered 0006 to 0011 in merge order.
- Test folders are Python packages so mypy can check every area's `conftest.py`.
- CI runs a pinned, checksum-verified gitleaks binary instead of gitleaks-action, which needs a licence key for organization repositories.
- Local API gains the methods that presence-gated CLI commands call; results now match the MCP tools.
- Setting names aligned across contracts; judge verdicts no longer pause runs at launch; the Linux sudo fallback refuses password-less sudo.
- Trust boundary and threat model no longer claim a split admin socket for Box (proposal X5).
- X5 accepted: the local API contract, threat model and trust boundary describe the decision and admin sockets.
- SECURITY.md says the security mailbox is not yet confirmed. NOTICE lists every planned Strands source and no longer states an unconfirmed copyright holder for Decider.

### Fixed

- Self-protection missed admin commands inside a quoted string or an argument list: `bash -c 'krewkal run resume'`, `os.system('krewkal run resume')` and `['krewkal', 'approve', ...]` are now denied (ADR 0027).
- Post addressing from a real factory run (ADR 0022): the MCP `post` tool and `post.create` read `to` as `"run"`, `["run"]`, a quoted `"\"run\""` or a JSON-encoded list; a handoff without named agents, or a recipient outside the run, fails with a message that says to call `run_status`; the `post` tool, `to` and `kind` descriptions explain addressing.
- `max_agents` counts active memberships, and the MCP server calls the new `agent.leave` when its session ends, so sessions that run one after another no longer hit `cap_exceeded`. Hook calls never created memberships; the cap was used up by memberships that were never released.
- False denies from a real multi-agent factory run (ADR 0021). `sed -i` and `perl -i` scripts, BSD backup suffixes and `-e` expressions are no longer parsed as write paths, so `builtin.scope` no longer denies `sed -i '' 's/a/b/' file` on the script text. Self-protection no longer counts `2>/dev/null`, `>/dev/null` or `2>&1` as a write, so read-only commands that mention the workspace `.krewkal/policy.yml` proceed; writes, deletes and moves there stay denied.
- Self-protection now denies agent reads of `$KREWKAL_HOME` (file tools and shell commands that name it), kill files excepted, matching the Box profile.
- `builtin.scope` deny messages name the allowed write globs and the scratch location, or say that none is set.
- `run start` on a task file with missing sections names every missing section in the error message, not only in `problems`.

- Review of phase 2 (ADR 0020). Path attachment refs on posts are now safety-checked and redacted on write and on every delivery; before, an injection sent as a path ref reached every reader with `scan="pass"`.
- Ending a paused run needs presence (new action `run_end_paused`); before, `run.end` on the admin socket lifted a pause with no person.
- A judge `key_ref` may not name KrewKal's own keychain service `dev.krewkal`; before, a profile could send the store or recorder key to a judge endpoint, and `judge set-key` could overwrite it.
- The judge public-address check refuses every address that is not globally reachable, including `100.64.0.0/10`.
- `krewkal connect` keeps the previous Kiro default agent across a reconnect, refuses to connect a tool at a second scope (which left fail-closed hooks behind after uninstall), never overwrites an earlier backup, and writes through symlinked settings files.
- `lesson.reject` writes a `lesson.rejected` record.
- README: the built parts are no longer listed as planned.

- The Box shim launcher exits 2 on the policy path when KrewKal cannot be imported; exit 1 would have let Claude Code run the tool.
- Decision records carry `gen_ai.agent.id` and, where reported, `gen_ai.agent.name`, so the recorder tells a subagent's call from the lead's.
- The decider serve tests' stand-in server no longer does a reverse name lookup before listening, which timed them out on the hosted macOS runner.
- Two made-up judge test keys in history are listed in `.gitleaksignore` by fingerprint.
- The hook shim never writes stdout that is not a JSON object with exit 0 where the tool reads JSON, and a failed stdout write on the policy path becomes stderr plus exit 2. Claude Code runs the tool on non-JSON stdout at exit 0 even with `onFailure: "block"` (ADR 0014).

- Hook calls from a session that joined a run stay with that run when the session's working directory leaves the workspace, so `cd /tmp` no longer escapes a kill, a pause, the caps or the policy rules (ADR 0013).
- The hook shim no longer exits 1 on an unexpected error such as a deeply nested tool input; the policy path now denies (exit 2), because Claude Code and Codex let a call through on exit 1.
- The presence gate also limits prompts over all targets (6 per 5 minutes, unmeasured), so a stream of new approval ids cannot raise unlimited prompts (X7).
- `builtin.self_protection` denies `krewkal run end` from an agent's shell, which let an agent end its run at a cap and continue with no run.
- The approval prompt shows the end of a long or space-padded tool input instead of only its first 200 characters.
- A killed run's per-run kill file no longer blocks a later run in the same workspace: the daemon removes `runs/<run_id>/workspace` once the run's final state is stored. Hooks in a workspace whose last run was killed or expired are still denied until a new run starts.
