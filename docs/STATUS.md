# Status

Last updated: 2026-12-21.

Labels: **built** means code exists in this repository. **tested** means our own automated tests cover it. **planned** means nothing is written yet. **unmeasured** means a number is a starting value, not a measured one.

## Summary

Phase 1 is integrated on `main`. A person can run `krewkal init`, apply a policy, start a run from a task file, have the hook shim decide each tool call, kill the run, and check the signed flight recorder with `krewkal verify`. The daemon writes every run event, decision, presence check, approval and policy apply to the hash chain. This journey is covered by an end-to-end test from the source checkout and by a new-user test that installs the built wheel into a fresh virtual environment.

What these tests do not show: no real OS presence prompt (Touch ID, password dialog, polkit agent) has been answered by a person; presence in tests uses the guarded test mode. The KrewKal shim has not run inside a live agent tool. Spike runs on 2026-12-21 checked each tool's own hook behaviour live with test hooks (Claude Code 2.1.353, Kiro CLI 3.5.0, Kiro Crew 0.13.1, cursor-agent CLI 2026.11.22, Box 0.1.11), and the contracts, levels and shim now follow them (ADR 0014). There is no `krewkal connect` yet, so a person would have to write hook settings by hand.

## By area

| Area | State | Notes |
|---|---|---|
| Package layout, packaging, CI | built, tested | CI runs ruff, mypy, pytest, pip-audit and a gitleaks scan of the full history on macOS and Linux. The wheel carries the contract schemas |
| Repository hygiene checks | built, tested | ASCII, banned names and clean-room identifiers over every text file. The check for copied Agent Mail identifiers (spec section 4.6) is not built |
| Daemon `krewkald` | built, tested | Decision and admin sockets (X5), peer-uid check, framing limits, pid lock, timer. Hosts the run, agent, hook, approval, policy, `recorder.verify` and `doctor.fix` methods. `hook.decide` also serves SDK clients with an agent token (tested against the daemon here; `krewkal-strands` is tested against its own fake daemon only). Other local API methods answer `method_not_found` with `planned: true`. Per-request time limits are left to clients |
| Run lifecycle, caps, deadlines, kill files | built, tested | State machine per run.md; presence for start and resume; X1 and X2; kill files latched; a killed or expired run keeps its workspace blocked until a new run starts; a hook session that joined a run stays bound to it when its working directory moves (ADR 0013). Tool calls from hooks are counted against total caps; per-agent counting needs registered agents (MCP, planned) |
| Encrypted store and keys | built, tested | AES-256-GCM content fields, blind FTS5 index, wrong-key refusal, key rotation. OS keychain through `keyring`, or 0600 files only with `--insecure-file-keys`. The real OS keychain test is opt-in (`KREWKAL_TEST_OS_KEYCHAIN=1`) and has not passed on a developer machine yet: it waited on a keychain prompt |
| Human presence | built, tested | macOS LocalAuthentication helper (built with `swiftc`, hash-pinned, signature-checked), Linux polkit, prompt rate limits (3 per 60 s per target and 6 per 5 minutes overall, both unmeasured), guarded test mode. The opt-in sudo fallback is written and unit-tested but the daemon does not use it yet, even when `linux_fallback = "sudo"` is set. No test answers a real OS prompt |
| Hook shim (`krewkal hook`) | built, tested | Claude Code, Codex, Cursor, Kiro CLI and Kiro Crew mappings. Tool names and failure rules follow the live spike runs where a run covered them (ADR 0014); five fixtures are shaped from live payloads, the rest from documentation. Fail-closed policy path; stdout written once and checked to be a JSON object where the tool reads JSON, with stderr plus exit 2 on a bad answer or a failed write. Kill files checked without the daemon. Not built: payload by argv or environment for Box, the Cursor and Claude-format dedupe on `cursor_version`. Shim p95 36 ms on one Apple M4 Pro (`proof/benchmarks/`); in the end-to-end test a denied call after a kill takes about 35 ms on the same kind of machine |
| Decision engine | built, tested | Run checks, `builtin.self_protection`, `builtin.team_inbox_write`, `command`, `tool`, `path` and `egress` policy rules, the shadow built-ins (`builtin.scope`, `builtin.freeze`, `builtin.egress_default`, `builtin.privilege_escalation`, `builtin.delete_outside_workspace`) with per-rule shadow or enforce, shadow alerts recorded, composition, Confirm approvals bound to the request hash and single use. Command patterns run with a 20 ms timeout per search (`regex` package) and a timeout counts as a match. Shell parsing for paths and hosts is best effort (ADR 0015) |
| Policy files | built, tested | Load, schema validation, hash, version check, pattern compile and timing with the `regex` timeout, `policy apply` with presence and a diff summary in the prompt, `policy status`, `policy check`, `policy diff`, the `builtin.policy_unapproved` alert (once per new file hash), runs pinned to the policy version and resolved limits they started with (ADR 0015) |
| Drift rules | built, tested; measured on synthetic data only | Task binding, post caps, `off_task`, `repetition` (hash and MinHash), `done_drought`, `non_task_artifact`, `encoding`, `post_rate`, `builtin.encoding`, alert to pause or kill. Run in the proof harness and, for `non_task_artifact`, on PostToolUse write paths; on posts once the board is built. Synthetic held-out: 12.1 false alerts per 1,000 benign posts, all rules in shadow (`proof/results/drift-rules-rules-only.md`) |
| End-of-run acceptance check | built, tested | Advisory word match of the task's acceptance criteria against written paths on `run end`, recorded as `run.acceptance_checked`. Post text joins the evidence when the board is built |
| Flight recorder | built, tested | Hash chain, signed checkpoints after every state change, key rotation, git anchor, bundles, offline verify; wired into the daemon. Anchor tested against a local bare repository only. Not built: new chain segment after a corrupt last line, anchor credential from the keychain, daemon handlers for export, key rotation and anchor commands, bundle encryption (P1) |
| CLI | built, tested | `init`, `run start\|status\|pause\|kill\|resume\|end`, `policy status\|diff\|apply\|check`, `approve`, `deny`, `verify`, `doctor` (first slice: home, sockets, presence, shim hash), `hook`. `doctor --fix` repairs nothing yet. Not built: `connect`, `disconnect`, `board`, `alerts`, `export`, `judge`, `box`, `console`, `recorder`, `uninstall`, `mcp` |
| Task files | built, tested | Code task and SOP formats, front matter merged tighten-only with the policy |
| User config | built, tested | Load, validate, hand-edit detection that turns judges off |
| guard (safety checks) | built, tested | Clean-room design in `docs/contracts/safety-checks.md`. Held-out results on our own single-author test set in `proof/safety-checks-eval.md`. Thresholds unmeasured. Not wired to posts yet, which are planned; its encoding and hidden-character detectors also back the `encoding` drift metric |
| board (posts, inbox, lessons) | planned | The run object lives in `krewkal.board.run` |
| judge (anthropic, openai_compatible, bedrock, decider) | planned | Off by default |
| connectors (`krewkal connect` for each tool) | planned | Each tool's hook behaviour was checked live with test hooks in the spikes (trust-boundary.md section 4, "Live-tested" column). What `connect` must write is now specified: Claude Code plugin with `onFailure: "block"`; Kiro CLI `~/.kiro/hooks/krewkal.json` and a default agent file; Kiro Crew `hooks.json`; Cursor `failClosed: true` |
| mcp server | planned | |
| console | planned | |
| integrations (Box, decider setup) | planned | Box and decider behaviour measured in the spikes (box.md, judge.md section 6); nothing built here |
| proof (scenarios, false-alert harness, live runs) | harness built, tested; scenarios planned | Synthetic drift dataset (about 60 runs, dev and held-out), runner, reference detectors and the KrewKal drift-rule adapter in `proof/harness/`. Drift rules measured rules-only on the synthetic held-out split (`proof/results/`). S1 to S11 are skeletons, all NOT RUN. Hard-negative labels await human review |
| release (signing, SBOM, install script) | planned | |

## Evidence

- `tests/e2e/test_phase1_demo.py` and `tests/journeys/test_new_user_phase1.py` run the phase 1 journey with real processes in a temporary HOME and print their timings (kill to first denied call, denied-call latency). These are our own tests on our own machines, not independent measurements.
- One benchmark file: hook shim latency on one machine (`proof/benchmarks/shim-latency-darwin.json`).
- Drift rules, rules only, on the synthetic dataset: `proof/results/drift-rules-rules-only.md` with the JSON reports. Synthetic, generator-labelled, single author; not a detection rate.
- No scenario results or live runs of the KrewKal shim exist yet. The spike runs of 2026-12-21 are evidence about each tool's hooks, not KrewKal results, and their logs stay in the spikes workspace.
