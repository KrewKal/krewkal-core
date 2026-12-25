# Flight recorder

Contracts: `krewkal.record/1`, `krewkal.checkpoint/1`, `krewkal.key/1`, `krewkal.bundle/1`. Schema: [`record.schema.json`](record.schema.json) (record at the root; checkpoint, key entry and bundle manifest in `$defs`). Owner: recorder. Status: built and tested in `src/krewkal/recorder/` (chain, checkpoints, keys and rotation, git anchor, bundles, verify), and wired into the daemon ([ADR 0012](../adr/0012-phase-1-integration.md)); export, key rotation and anchor commands through the daemon are planned. Implementation decisions: [ADR 0007](../adr/0007-recorder-implementation.md).

**Clean-room design.** This format is designed fresh for this repository ([ADR 0002](../adr/0002-clean-room-and-licence.md)). It does not follow the chain format or the signer of the earlier internal guard package, and implementers do not read that code. It uses no HMAC: integrity comes from the hash chain, and authenticity from Ed25519 signatures over checkpoints.

## 1. Files

All under `$KREWKAL_HOME/recorder/`, directory mode 0700, files 0600.

| File | Content |
|---|---|
| `records.jsonl` | one record per line, append-only |
| `checkpoints.jsonl` | one signed checkpoint per line |
| `keys.jsonl` | public keys and rotations |
| `anchors.jsonl` | local log of anchor pushes (commit id, checkpoint seq) |
| `chain_id` | the chain id, written once at init |

One chain per `$KREWKAL_HOME`, shared by all runs. `run_id` is a field on each record. The private signing key is in the OS keychain (macOS Keychain, Linux Secret Service), never in these files; a file fallback prints a warning on every daemon start (spec section 3.11).

## 2. Record

| Field | Meaning |
|---|---|
| `schema` | `krewkal.record/1` |
| `chain_id` | `chn_` ULID, fixed at init |
| `seq` | 0, 1, 2, ... with no gaps |
| `record_id` | `rec_` ULID |
| `ts` | daemon clock, UTC, milliseconds |
| `run_id` | when the record belongs to a run |
| `type` | event type (schema enum) |
| `actor` | `agent` (with `agent_ref`, `tool`), `person` (with `os_user`), `daemon`, `box` or `judge` |
| `attrs` | content-free attributes (section 2.1) |
| `prev` | `hash` of record `seq - 1`; for seq 0, `sha256:` and 64 zeros |
| `hash` | section 3 |

The first record of a chain is `daemon.started`.

`run.acceptance_checked` (added with [ADR 0015](../adr/0015-policy-evaluation-and-drift-rules.md)) records the advisory end-of-run check: counts and indexes only, never criterion text. `run.summarized` (added with [ADR 0025](../adr/0025-value-surfaces.md)) records the end-of-run summary once per run: integer counts only ([surfaces.md](surfaces.md) section 5). An automatic run ([ADR 0030](../adr/0030-automatic-runs.md)) has actor `daemon` on `run.started`, with `krewkal.presence.method: none` and `krewkal.run.auto: true`; it ends with `run.state_changed` reason `idle` when no agent called in for its idle window. `run.expired_auto_fallback` ([ADR 0031b](../adr/0031b-expired-automatic-runs.md)) is written once, actor `daemon`, when an automatic run reaches its deadline while active and its workspace falls back to the policy's `no_run` setting: `krewkal.run.no_run` (`proceed`, `guide` or `deny`) and `krewkal.run.state_reason` (`deadline`). `run.task_set` (ADR 0030) records once per automatic run whether the person's first prompt gave its task line: `krewkal.task.source` (`prompt` or `default`), `krewkal.scan.result`, `krewkal.scan.families`, `krewkal.secrets.redacted` (a count) and, when the line was used, `krewkal.content_sha256` of the line; never the prompt or the line. `alert` records carry `error.type` `policy_alert`, `shadow_alert`, `drift_alert` or `policy_unapproved`, and the rule ids in `krewkal.rule.ids`.

### 2.1 Content-free attributes

Records hold ids, counts, hashes, rule ids, outcomes and short labels. They never hold post text, lesson text, prompts, tool input or tool output. Content lives in the encrypted store and in incident bundles under a scrub preset.

File content that a tool hands to a hook is never stored anywhere, encrypted or not. Cursor's `beforeReadFile` sends the full file content, even for a read the hook then denies (observed, [hook-events.md](hook-events.md) section 3.3). The shim drops it before the event leaves the process and keeps only its SHA-256 (`tool_input._krewkal_content_sha256`), so the content never reaches the daemon, the store or a record. A connector for any other tool that sends file content follows the same rule.

- Keys match `^(gen_ai|krewkal|file|process|server|error)\.`, and keys ending in `body`, `text`, `content`, `prompt`, `message`, `messages`, `arguments`, `args`, `input`, `output`, `completion`, `subject` or `query` are rejected.
- Values are printable ASCII strings (space to `~`) of at most 256 characters, integers from -(2^53 - 1) to 2^53 - 1, booleans, null, or arrays of at most 32 short strings or integers. **No floats anywhere in a record**: scores are integer percentages and durations are integer microseconds or milliseconds.
- The append function validates every record against the schema and refuses on failure. That refusal is `recorder_unavailable` for the caller ([decision.md](decision.md) section 7).

### 2.2 Attribute names

OpenTelemetry GenAI semantic-convention names are used where they mean the same thing, as the Strands Agents SDK telemetry does:

| Attribute | Meaning |
|---|---|
| `gen_ai.operation.name` | `execute_tool` for tool decisions, `invoke_agent` for agent registration |
| `gen_ai.agent.id` | the tool-reported agent id (`reported_agent_id`) |
| `gen_ai.agent.name` | agent type where reported |
| `gen_ai.conversation.id` | the tool's session id |
| `gen_ai.tool.name` | raw tool name |
| `gen_ai.tool.call.id` | the tool's `tool_use_id` |
| `gen_ai.request.model` | model as reported |
| `gen_ai.provider.name` | judge provider on `judge.*` records |
| `file.path` | only for paths inside the workspace, workspace-relative; others are hashed into `krewkal.path_sha256` |
| `error.type` | on failures |

KrewKal names: `krewkal.decision.outcome`, `krewkal.decision.shadow_outcome`, `krewkal.decision.id`, `krewkal.rule.ids`, `krewkal.severity`, `krewkal.tool.normalized`, `krewkal.input_sha256`, `krewkal.content_sha256`, `krewkal.post.id`, `krewkal.post.kind`, `krewkal.post.bytes`, `krewkal.scan.result`, `krewkal.scan.families`, `krewkal.run.state`, `krewkal.run.state_reason`, `krewkal.policy.sha256`, `krewkal.policy.file_sha256`, `krewkal.policy.version`, `krewkal.task.sha256`, `krewkal.approval.id`, `krewkal.presence.method`, `krewkal.presence.result`, `krewkal.latency_us`, `krewkal.checkpoint.seq`, `krewkal.anchor.commit`, `krewkal.box.action`, `krewkal.box.rule`, `krewkal.box.cause`, `krewkal.box.enforced`, `krewkal.box.run_id`, `krewkal.box.description`, `krewkal.judge.config_sha256`, `krewkal.judge.profile`, `krewkal.judge.verdict`, `krewkal.judge.confidence_pct`, `krewkal.checkpoint.sha256`, `krewkal.presence.action`, `krewkal.presence.request_sha256`, `krewkal.box.profile_sha256`, `krewkal.daemon.pid`, `krewkal.cap.name`, `krewkal.heartbeat.gap_s`, `krewkal.lesson.id`, `krewkal.post.withheld`, `krewkal.post.copy_of`, `krewkal.post.copy_depth`, `krewkal.key.id`, `krewkal.key.replaces`, `krewkal.recorder.key_store`, `krewkal.bundle.id`, `krewkal.bundle.sha256`, `krewkal.bundle.scrub`, `krewkal.acceptance.passed`, `krewkal.acceptance.criteria`, `krewkal.acceptance.covered`, `krewkal.acceptance.uncovered` (indexes of criteria with no evidence), `krewkal.box.version`, `krewkal.box.telemetry`, `krewkal.box.malformed`, `krewkal.judge.decider_lock_sha256`, `krewkal.run.auto`, `krewkal.task.source`, `krewkal.secrets.redacted`. Other names: `process.pid` (the requesting client process on `run.started`). New names are added in this file first.

Board names (records `post.created`, `post.withheld`, `post.delivered`, `inbox.read`, `lesson.kept`, `lesson.recalled`; [post.md](post.md), [report.md](report.md) section 2.1): `krewkal.scan.secrets_redacted` (how many secrets the secret scan replaced in a post or lesson; a count, never the secret or its type), `krewkal.post.stage` (`write` or `delivery`, on `post.withheld`), `krewkal.post.author` (the author's `agent_ref`, on `post.delivered`), `krewkal.inbox.delivered`, `krewkal.inbox.withheld`, `krewkal.inbox.more` (one `inbox.read` per inbox call: posts delivered with their text, posts delivered as withheld markers, and whether more were waiting), `krewkal.lesson.ids`, `krewkal.lesson.count`, `krewkal.lesson.withheld_count` (one `lesson.recalled` per recall call, also when nothing matched: the ids handed out, how many with text, how many as withheld markers), `krewkal.lesson.source` (`recall` for an MCP `recall` call, `injection` for lessons handed out through a context hook, [mcp-tools.md](mcp-tools.md) section 5.1; on an injection record the ids are only those injected with text and `withheld_count` counts lessons left out), `krewkal.post.channel` (`inbox` or `push`, on `post.delivered`), `krewkal.inbox.source` (`inbox` for an MCP `inbox` call, `push` for posts put into an agent's context through a context hook, [mcp-tools.md](mcp-tools.md) section 5.2), `krewkal.inbox.trigger` (the hook event of a push: `session_start`, `subagent_start` or `post_tool`), `krewkal.post.ids` (the post ids a push handed out with text, at most 32), `krewkal.drift.source` (`post` or `write`, on drift `alert` records; a drift alert from a post also carries `krewkal.post.id`). `post.created` also carries `krewkal.post.copy_of` (null when the post is not a near-copy) and `krewkal.post.copy_depth`.

Summary names (record `run.summarized`, [surfaces.md](surfaces.md) section 5), integers: `krewkal.summary.records`, `krewkal.summary.agents`, `krewkal.summary.posts`, `krewkal.summary.inbox_reads`, `krewkal.summary.lessons_proposed`, `krewkal.summary.lessons_waiting`, `krewkal.summary.lessons_recalled`, `krewkal.summary.lessons_injected`, `krewkal.summary.withheld`, `krewkal.summary.blocked`, `krewkal.summary.shadow`, `krewkal.summary.asked`, `krewkal.summary.cost_usd_micros`. `tool.connected` records for the status line and notification settings carry `krewkal.connector.action` `statusline_install`, `statusline_remove` or `notify_settings`.

Usage and trial names (records `usage.recorded`, `trial.started`, `trial.ended`; [report.md](report.md)): `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` (OpenTelemetry GenAI names), `krewkal.usage.cache_read_tokens`, `krewkal.usage.cache_write_tokens`, `krewkal.usage.cache_write_1h_tokens`, `krewkal.usage.message_count`, `krewkal.usage.tier`, `krewkal.usage.source`, `krewkal.transcript.path_sha256`, `krewkal.cost.usd_micros`, `krewkal.cost.price_table`, `krewkal.trial.id`, `krewkal.trial.days`, `krewkal.trial.ends_at`, `krewkal.trial.end_reason`, `krewkal.trial.rules_enforced`, `krewkal.workspace.sha256`. A `usage.recorded` record holds numbers only: token counts and an integer cost in micro-USD for one transcript and one model, cumulative for that transcript. A later record for the same transcript and model replaces the earlier one when totals are read.

## 3. Canonical JSON and hashes

**Canonical JSON** of a value: UTF-8 bytes of `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`. Because records contain no floats and all strings are ASCII-escaped, this is byte-identical to RFC 8785 (JCS) output for the same value, so a verifier in another language can use a JCS library. This holds because every string in a record, checkpoint, key entry or manifest is printable ASCII and every integer is within the range a double holds exactly; the append function enforces both. Python escapes DEL and non-ASCII characters where JCS does not, so content objects (posts, lessons) that hold such characters hash the same only with this exact form.

**Record hash:**

```text
hash = "sha256:" + hex(SHA-256( b"krewkal.record/1\n" + canonical(record without "hash") ))
```

The prefix line separates record hashes from every other hash KrewKal computes. The same rule is used elsewhere with its own prefix: `krewkal.checkpoint/1\n`, `krewkal.key/1\n`, `krewkal.bundle/1\n`, and `krewkal.content/1\n` for `content_sha256` of posts and lessons.

## 4. Signed checkpoints

A checkpoint signs the chain head. It is written:

- every 256 records or every 60 s while records are being written, whichever comes first;
- on every run state change, incident, export and key rotation;
- on clean shutdown.

```json
{"schema":"krewkal.checkpoint/1","chain_id":"chn_...","seq":1041,"head_hash":"sha256:...","ts":"2026-12-21T10:15:02.120Z","key_id":"ed25519:9f2c4e1a7b3d5c60","prev_checkpoint":"sha256:...","reason":"state_change","sig":"..."}
```

- **Signing input:** `b"krewkal.checkpoint/1\n" + canonical(checkpoint without "sig")`.
- **`sig`:** Ed25519 (RFC 8032) over the signing input, base64url without padding.
- **`prev_checkpoint`:** SHA-256 of the previous checkpoint's signing input, so checkpoints form their own chain.
- After writing a checkpoint, the daemon appends a `checkpoint` record to the main chain with `krewkal.checkpoint.seq` and the checkpoint hash. That record is covered by the next checkpoint.

### 4.1 Keys and rotation

- `key_id` is `ed25519:` and the first 16 hex characters of SHA-256 over the raw 32-byte public key.
- `keys.jsonl` line 1 is the first key, self-signed (`signed_by` equals its own `key_id`). Signing input: `b"krewkal.key/1\n" + canonical(entry without "sig")`.
- `krewkal recorder rotate-key` (presence required) creates a new key, writes a key entry with `replaces` set to the old key and signed by the old key, writes a `key.rotated` record, then a checkpoint with `reason: rotation` signed by the new key.
- A verifier trusts a key only through an unbroken signature path from the first key, plus whatever pins it was given out of band (section 7).
- Key order is monotonic: once a checkpoint is signed by a later key on the path, a checkpoint signed by an earlier key fails verify (`retired_key`). The old private key is deleted from the key store after rotation.

## 5. Anchoring to a protected git remote

Without an external anchor, the chain is tamper-detectable only by someone who holds a copy or trusts the key; a same-user agent can rewrite the local files and re-sign. The anchor makes truncation and rewrites of history visible.

- **Target:** a git remote and branch the agents cannot write: a separate repository, or a branch with protection that forbids force-push and deletion. Never a branch of the working repository. Configured in user config: `[anchor] remote = "<url>"`, `branch = "anchors/<host-id>"`. Setting or changing it needs presence.
- **Content:** each anchored checkpoint is committed as `anchors/<chain_id>/<seq as 12 digits>.json` containing the checkpoint line, plus `anchors/<chain_id>/keys.jsonl`. Commits are append-only; the daemon never rewrites, amends or force-pushes.
- **When:** on every checkpoint with reason `state_change`, `incident`, `export` or `rotation`, and at most every 15 minutes while any run is active.
- **Credentials:** a deploy key or token held in the keychain, scoped to the anchor repository. On a user install an agent can read it; the remote's branch protection, not the credential, is what stops rewrites.
- A failed push writes `anchor.failed`, keeps the checkpoint queued, and retries with backoff. The console shows the age of the last successful anchor.
- S3 Object Lock is P1; a transparency log is P2.

## 6. Incident bundle

`krewkal export <run_id>` and every automatic incident write a bundle: an uncompressed POSIX `ustar` tar with entries in byte order of their paths, mtime 0, uid and gid 0, mode 0644, so the same inputs give the same bytes.

| Entry | Content |
|---|---|
| `manifest.json` | `$defs/bundle_manifest`: every other file with SHA-256 and size |
| `manifest.sig` | Ed25519 over `b"krewkal.bundle/1\n" + canonical(manifest)`, base64url, one line |
| `records.jsonl` | records `record_range.from_seq` to `to_seq`: the run's first record to the latest checkpoint after the run's last record. Records of other runs in that range are included as-is, since they are content-free and needed to check the chain. |
| `checkpoints.jsonl` | checkpoints covering the range, plus the one before it |
| `keys.jsonl` | the key path from the first key |
| `anchors.jsonl` | anchor commits for checkpoints in the range |
| `run.json` | the run object |
| `policy.json` | the approved policy in force (canonical JSON) |
| `task.md` | the task file as hashed at start |
| `content/posts.jsonl`, `content/lessons.jsonl` | scrubbed per preset; absent under `strict` |
| `VERIFY.txt` | how to run `krewkal verify <bundle>` offline |

Scrub presets:

| Preset | Posts and lessons | Paths | Presence |
|---|---|---|---|
| `strict` | not included | hashed | no |
| `standard` (default) | included; secrets, emails, home-directory paths and tokens over 20 characters of base64 alphabet replaced by `[scrubbed:<type>]` | workspace-relative kept, others hashed | no |
| `none` | included as stored | as stored | yes |

Each content line is canonical JSON `{"kind": "post"|"lesson", "id", "content_sha256", "scrubbed": bool, "content": {...}}`, where `content` is the object whose hash is `content_sha256` (for posts `{subject, body, attachments}`). Each included content line keeps its original `content_sha256`, so a verifier can check unscrubbed content against the record but cannot recover scrubbed text. `age` encryption of the whole bundle is P1 (`encryption: "age"`).

## 7. Verify algorithm

`krewkal verify [<bundle>|--local] [--pin <key_id>] [--anchors]` runs offline unless `--anchors` is given. It reports `pass`, `fail` or `pass_with_gaps` and every finding.

1. **Keys.** Read `keys.jsonl`. Line 1 must be self-signed and valid. Each later entry must be signed by the key it `replaces`. If `--pin` is given, the pinned key must be on this path, otherwise fail `untrusted_key`.
2. **Manifest (bundle only).** Check `manifest.sig` with `manifest.key_id`, which must be on the key path. Check every file's size and SHA-256. Fail on any extra or missing tar entry.
3. **Records.** For each line in order: it validates against the schema; `chain_id` matches; `seq` is the previous plus 1 (the first line may start above 0 only in a bundle, where its `prev` is checked against the covering checkpoint); `prev` equals the previous `hash`; recomputing `hash` gives the stored value. The first failure is reported with its seq and the check stops trusting later records.
4. **Checkpoints.** For each checkpoint: the signature is valid under its `key_id`, and that key was the current key at that point of the key path; `prev_checkpoint` links; the record at `seq` exists and its `hash` equals `head_hash`.
5. **Coverage.** Records after the last checkpoint are reported as `unsigned_tail` (a gap, not a failure). Under `--local`, a last checkpoint older than 5 minutes while the daemon is running is reported as `stale_checkpoint`.
6. **Gaps.** `heartbeat.gap` and `chain.gap` records are listed; they mean "the recorder was not running", which verify cannot fill in.
7. **Content (bundle only).** For each content line, recompute `content_sha256` for unscrubbed items and compare with the matching `post.created` or `lesson.kept` record.
8. **Anchors (`--anchors`).** Fetch the anchor branch read-only. Every anchored checkpoint must equal the local or bundled checkpoint with the same `seq` (else fail `anchor_mismatch`). If the anchor holds a checkpoint with a higher `seq` than the local chain, fail `truncated`.

Implementation notes (ADR 0007):

- Every line must be in canonical form; a line that parses to the same value but has different bytes fails. Without this, an edit such as changing the case of a `\u` escape would keep the hash.
- Each `checkpoint` record must name a checkpoint line with the same seq and hash, and each checkpoint must be followed by its `checkpoint` record. A missing record after the last checkpoint also fails (`checkpoint_record_missing`, ADR 0028): the recorder writes the two under one lock, and when it opens a chain whose last checkpoint signs the head (a crash between the two writes) it appends the missing `checkpoint` record before `daemon.started`, so only a removed last record, or a crash the daemon has not restarted after, leaves a chain ending at a checkpoint. `verify --local` reads checkpoints before records and re-reads the records once after 0.2 s when the last checkpoint has no record after it, so a running daemon between its two writes is not reported. Records after the last checkpoint are not signed; cutting only those cannot be detected from local files and needs the anchor (step 8). A bundle ends at its covering checkpoint, so its last marker is not expected.
- The `checkpoint` record that follows the last checkpoint is not reported as `unsigned_tail`: it only repeats the checkpoint's own hash.
- In a bundle, `task.md` must hash to `krewkal.task.sha256` on the run's `run.started` record.

Exit codes follow [cli.md](cli.md) section 1: 0 pass, 1 fail, 6 pass with gaps, 2 usage error (including an unreadable file or a missing `[anchor]` setting with `--anchors`). Finding codes: `bad_key`, `untrusted_key`, `retired_key`, `bad_bundle`, `bad_record`, `wrong_chain`, `seq_break`, `prev_mismatch`, `hash_mismatch`, `range_mismatch`, `bad_checkpoint`, `checkpoint_order`, `bad_signature`, `checkpoint_link`, `missing_records`, `record_unverified`, `head_mismatch`, `missing_checkpoint`, `checkpoint_record_missing`, `unsigned_tail`, `stale_checkpoint`, `heartbeat.gap`, `chain.gap`, `content_unrecorded`, `content_mismatch`, `no_anchor`, `anchor_unreachable`, `anchor_mismatch`, `anchor_rewritten`, `truncated`, `anchored` (info), `empty_chain` (info).

## 8. Acceptance checks

- Changing one byte of any record makes step 3 fail at that seq.
- Deleting the last 10 records and re-signing a checkpoint with the local key passes steps 1 to 7 and fails step 8 with `truncated` when an anchor holds the higher seq.
- A record with a float, a key ending in `.body`, or a 300-character string is refused by append.
- Hashes computed by the Python implementation match an independent JCS-based implementation on the test vectors in `tests/vectors/recorder/`.
- Two exports of the same run with the same preset produce byte-identical bundles except `bundle_id`, `created_at` and the signature.
