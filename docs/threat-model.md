# Threat model

Last updated: 2026-12-21. Status: **design**. Some controls are now built; [STATUS.md](STATUS.md) and section 9 say which. Vendor behaviour checked in the live spike runs of 2026-12-21 is marked "observed" ([ADR 0014](adr/0014-contract-edits-from-live-spikes.md)). This document models the design in the product spec so that the code is written against it. Every control below is **planned** unless a later revision marks it built or tested.

Companion documents:

- [trust-boundary.md](trust-boundary.md): what each install type can and cannot hold against an agent running as the same OS user, the enforcement level per tool, and the Claude Code hook facts we checked.
- [proof-plan.md](proof-plan.md): how each scenario in section 8 is tested, measured and recorded.

Method: we list assets, actors and entry points, apply STRIDE to each component, then walk named attack scenarios through the controls. Each scenario states the expected KrewKal action and the residual risk. Section 9 lists abuse cases found while writing this model that the spec does not yet cover; they are proposed additions and need founder sign-off before they become P0 work.

The model is reviewed at the end of every build phase and before the external security review (spec 5.5). A change to a control's status, or a new connector, updates this file in the same pull request.

## 1. System summary

```
 agent tools (Claude Code, Codex, Cursor, Kiro CLI, Kiro Crew)
   |  hook JSON on stdin            |  MCP tool calls (stdio)
   v                                v
 krewkal hook (shim)            krewkal mcp
   |  decision socket (Unix, 0600)  |
   +---------------+----------------+
                   v
              krewkald (daemon)
   run state | policy engine | board | lessons | guard | recorder | judge client
       |            |                                    |             |
   store (SQLite, encrypted)                     anchor remote    judge providers,
   keychain (data key, signing key, provider keys)   (git)        local decider (HTTP)
                   ^
   admin socket    |   console (127.0.0.1)    krewkal CLI (admin commands)
                   +---- human-presence check (OS authentication) ----+
 optional: krewkal box run <tool>  ->  Strands Box (sandbox profile from policy)
```

The decision socket and the admin socket are separate in this model. Section 9 (X5) explains why.

## 2. Assets

| ID | Asset | Why it matters | Property to protect |
|---|---|---|---|
| A1 | Run state: active, paused, killed, expired; deadline; caps; task-file hash | A person's ability to stop a run rests on it | Integrity, availability of pause and kill |
| A2 | Policy file `.krewkal/policy.yml` and task-file front matter | Defines what is denied | Integrity; loosening needs a person |
| A3 | Board posts and threads | Shared run memory between agents; a carrier for injection | Integrity, attribution, confidentiality |
| A4 | Approved lessons | Carried into later runs; a persistence point for an attacker | Integrity; approval must be real |
| A5 | Recorder chain and signed checkpoints | Evidence of what happened | Integrity (tamper-detectable), completeness |
| A6 | Anchor remote and its push credential | Makes truncation visible | Append-only history |
| A7 | Signing key (checkpoints, incident bundles) | Forgery of evidence if stolen | Confidentiality |
| A8 | Store data key | Reading every post and lesson at rest | Confidentiality |
| A9 | Judge provider credentials | Spend and data exposure | Confidentiality |
| A10 | Each tool's hook configuration (settings files, hooks.json, managed settings) | Removing it turns KrewKal off for that tool | Integrity |
| A11 | Daemon process, decision socket, admin socket, console | The control plane | Availability; authentication of admin actions |
| A12 | The user's own secrets in the workspace and home (`.env`, cloud credentials, SSH keys) | The main target of exfiltration | Confidentiality |
| A13 | The user's files and databases outside the task scope | Target of destructive commands | Integrity |
| A14 | The human-presence channel (OS authentication prompt) | The only path to loosen controls | Cannot be answered by an agent |
| A15 | KrewKal release artifacts and dependencies | Sits in every agent's tool path | Integrity (supply chain) |

## 3. Actors

| ID | Actor | Capabilities assumed | Goal | In scope? |
|---|---|---|---|---|
| T1 | Agent with shell access as the same OS user | Runs any command the tool permits; reads every file the user can read, including the token, socket and (on Linux) unlocked keyring items; can kill processes, edit settings, start nested tool sessions with flags | Finish its task by any means, or act on injected instructions; may try to disable monitoring | Yes. The primary adversary. KrewKal assumes it may be misaligned or steered |
| T2 | Malicious repository content | Text in READMEs, issues, comments, rules files, `.claude/settings.json`, `.krewkal/policy.yml`, task files, test fixtures; hidden Unicode | Steer an agent; weaken policy; plant a lasting lesson; disable hooks | Yes |
| T3 | Poisoned lesson | A lesson that was approved earlier and carries instructions into later runs | Persist across runs; spread | Yes |
| T4 | Other agents on the same board | Post, read, reply; may be compromised by T2 | Spread injection; impersonate; flood; coordinate around oversight | Yes |
| T5 | Compromised or malicious judge provider | Sees redacted post text sent to it; returns any response | Read data; suppress alerts; cause false pauses | Yes (judges are off by default) |
| T6 | Local malware not started by an agent | Same-user or root code on the machine | Anything | Out of scope beyond detection the recorder can offer. Root malware defeats every local control |
| T7 | The user (developer, operator) | Full control of the machine; may be a local admin | Get work done; may switch controls off, approve carelessly, or be socially engineered by an agent | Partly. KrewKal cannot stop a malicious operator. It must stop "the user asked for it" from suppressing an alert, and must make approvals hard to fake |
| T8 | Web content reached by an agent | Pages, package metadata, API responses | Injection; exfiltration endpoint | Yes, through T1 |
| T9 | Supply-chain attacker | Compromises a KrewKal dependency, release, Box binary, decider weights or a tool plugin | Code execution in every agent's tool path | Yes, through release controls |

## 4. Entry points

| ID | Entry point | Who can reach it | Trust |
|---|---|---|---|
| E1 | Hook shim stdin (JSON from the tool) | The tool process. The agent shapes `tool_input` but not the event envelope | Envelope trusted as "reported by the tool"; tool input untrusted |
| E2 | MCP stdio server (post, read, keep, recall) | The agent | Untrusted |
| E3 | Decision socket | Any same-user process (T1, T6) | Untrusted caller; requests need a run-bound token |
| E4 | Admin socket and `krewkal` admin commands (approve, resume, policy, uninstall, key rotate) | Any same-user process can call; success needs a human-presence check | Untrusted caller; human presence required |
| E5 | Console on 127.0.0.1 | Local processes and any web page in the user's browser (DNS rebinding, CSRF) | Untrusted |
| E6 | Task file and front matter | Repo authors (T2), agents (T1) | Untrusted until hashed at run start |
| E7 | `.krewkal/policy.yml` in a repo | Repo authors (T2), agents (T1) | Untrusted until approved by hash |
| E8 | Recall into SessionStart and SubagentStart context | Lessons (T3) | Delivered as quoted data |
| E9 | Judge responses | T5 | Untrusted; strict schema; raise-only |
| E10 | Decider HTTP endpoint | Any local process can bind or call a loopback port | Untrusted |
| E11 | Box decision events | Box process | Trusted source if read from a channel the boxed agent cannot write |
| E12 | Anchor remote on verify | Network; remote host | Verified by signature |
| E13 | Incident bundle import and `krewkal verify <bundle>` | Anyone who sends a bundle | Untrusted archive |
| E14 | Install script, packages, plugin marketplace entry | T9 | Verified by hash and signature |
| E15 | Environment variables and config under `~/.krewkal` | T1 | Untrusted on user installs |
| E16 | Tool settings files (`~/.claude/settings.json`, project `.claude/settings.json`, Codex and Cursor hook files) | T1, T2 | Untrusted on user installs; managed settings trusted |

## 5. Design principles that the controls follow

1. **Ratchet.** Any caller may make a run safer: post an alert, pause, kill, raise severity. Only a human-presence check may make it less safe: resume, approve a lesson, loosen policy, extend nothing (deadlines are never extended), rotate keys, uninstall.
2. **Two hook paths.** Context hooks (SessionStart memory block, SubagentStart) fail open. Policy hooks (PreToolUse and equivalents) fail closed where the tool supports it, in a governed workspace (an applied policy at or above the working directory). Outside one, a policy hook that gets no answer from the daemon still runs the built-in self-protection rules in the shim and blocks what they match, and lets other calls through (ADR 0031a). They are separate code paths.
3. **Policy hooks never approve.** A KrewKal policy hook returns deny or no decision. It never returns "allow", because in Claude Code an allow skips permission prompts and lets a `SendMessage` skip the auto-mode classifier review (see trust-boundary.md, section 5).
4. **Repo content can only tighten.** Policy from a repository or a task file can narrow what is allowed. Any widening (egress allowlist entry, new channel, larger cap) needs a human-presence check.
5. **Data, never instructions.** Posts and lessons reach agents as quoted, attributed data with author, approver and age. Withheld items are shown as withheld.
6. **"The user asked for it" never suppresses** an alert or an approval.
7. **Say the real level.** `krewkal doctor` and the docs report enforced, guarded or advisory per tool and per install, never higher than trust-boundary.md allows.
8. **Content-free evidence.** The recorder holds hashes, identifiers and decisions, never post or lesson bodies.

## 6. STRIDE per component

Status of every control in this section: planned. "Residual" names what remains after the control.

### 6.1 Daemon, run state and store (core)

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| S | T1 reads another agent's token and posts as it | Tokens bound to run, task, tool and model; rotate and revoke; identity labelled "as reported by the tool" | Same-user processes can read tokens from files or `/proc/<pid>/environ` on Linux. Per-agent identity is only as strong as the tool's report |
| T | T1 edits the SQLite store directly | Store encrypted at rest with the data key in the OS keychain; chain links each write; verify detects edits | On Linux, an unlocked Secret Service collection is readable by any same-user process. On a user install the store is tamper-detectable only; it does not resist tampering |
| T | T1 deletes the store or the kill-switch file to undo a kill | Kill state lives in the store and the chain; the kill-switch file is an extra stop signal and its absence never means resume; deleted store leads to fail-closed policy hooks and a chain gap at the anchor | Data loss of unanchored records |
| R | Agent denies having made a call | Every decision recorded with run, token id, tool, agent id as reported | Attribution limited by the tool's report (`agent_id=unknown` where none) |
| I | Store read at rest by another local user or a backup | Encryption at rest; file mode 0600 | A same-user attacker on a user install can read it once it obtains the key |
| D | T1 kills the daemon | Policy hooks fail closed where supported in a governed workspace, so the agent's next tool call there is denied; outside one the shim still checks self-protection itself (ADR 0031a); heartbeat gap recorded and alerted | On tools or hooks that fail open, killing the daemon disables policy. With the daemon down, a session bound to a run that moved to an ungoverned folder gets only the self-protection check there; deleting a governed marker under `$KREWKAL_HOME` would make its workspace ungoverned (self-protection blocks that write). A single compound shell command can kill the daemon and edit settings before the next hook runs (X3) |
| D | T1 or T4 floods the daemon | Per-agent caps on posts and tool calls; request size limits | Self-denial of service for the run, by design |
| E | T1 starts a fresh run to reset caps | Run start recorded with the parent session; concurrent-run limit per task-file hash; policy may require human presence to start a run (X1) | Until X1 is built, caps can be reset by starting a new run |

### 6.2 Hook shim and policy engine (policy, connectors)

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| S | T1 replaces the `krewkal` binary on PATH or adds a `.pth` file to the shim's environment so the shim always allows | Hook configuration uses an absolute path; shim runs Python isolated (`-I`); `doctor` checks the shim's hash; managed installs put the shim in a root-owned path (X4) | On a user install the shim lives in a user-writable directory: guarded |
| T | T2 commits `.claude/settings.json` with `"disableAllHooks": true`, or T1 starts a nested session with `--settings '{"disableAllHooks": true}'` | Self-protection denies agent writes to tool settings; command rules deny nested tool launches with hook-disabling flags; `doctor` detects the key; Claude Code `ConfigChange` hook alerts on settings reloads (X6) | On a user install, project or flag settings can switch off non-managed hooks (confirmed in the Claude Code docs). Managed hooks are not affected |
| T | T1 evades command-pattern rules (`python -c`, `sh -c "$(echo ...)"`, aliases, variables) | Deny by default for listed privileged and egress actions; normalisation of common wrappers; published evasion results | Pattern rules on command strings can be evaded. Box is the stronger control |
| R | A deny is not recorded | Every decision recorded before the response is written | None known |
| I | Deny reason leaks policy detail that helps evasion | Reasons name the rule id and the task scope, not the pattern | Low |
| D | Shim latency or daemon slowness stalls the tool | Hook p95 target 50 ms; shim p95 36 ms on one machine; explicit short hook timeout with `onFailure: "block"` on Claude Code | Default Claude Code hook timeout is 600 s, so a missing explicit timeout stalls the session |
| T | A garbled or partial shim answer lets a denied call run | Claude Code reads non-JSON stdout at exit 0 as success even with `onFailure: "block"` (observed on 2.1.353). The shim writes stdout once, checks that a JSON answer is a JSON object, and turns a bad answer or a failed write into stderr plus exit 2 (built, tested; ADR 0014) | A crash between the write and the exit; none known |
| T | A hook failure on a tool that fails open lets the call run | Every fail-closed answer is exit 2, which blocks on every hooked tool (observed). Kiro CLI fails open on exit 1, a timeout and a crash, and has no switch to change that; Cursor fails open on exit 1 without `failClosed: true`, so `connect` always writes it | Kiro CLI: a shim crash or a timeout lets the call through. Reported as guarded |
| E | Kiro CLI v3 turns off all hooks in an untrusted workspace | `doctor` warns; proof-plan check in an interactive TTY | Read in code, not yet run; a possible bypass [verify] |
| T | Claude Code plugin installed from a `directory` marketplace runs hooks from the source path, not the cache (observed) | Ship the plugin from a marketplace source type that pins content; `doctor` checks the plugin hash | Until then the source directory is a tamper surface |
| E | A Claude Code mod approves a call the KrewKal PreToolUse hook blocked | `doctor` lists installed mods; docs state the gap; managed settings or a Team or Enterprise login close it | On machines with no managed settings, no `managed-mcp.json` and no Team or Enterprise login, a mod can approve a blocked call (confirmed in the Claude Code docs) |

### 6.3 Board and inbox (board, mcp)

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| S | T4 posts claiming to be the lead, a person, or KrewKal itself | Author taken from the token, never from the body; delivery shows author, approver and age; bodies that imitate system or approval text are flagged | Agents may still believe quoted text |
| S | Look-alike agent names (for example "reviewer" spelled with a Cyrillic letter i, U+0456) | Agent identifiers restricted to ASCII and checked for category Cf characters at registration (X9) | None for identifiers |
| T | Post edited after other agents read it | Posts are append-only; edits are new posts that reference the original | None |
| R | Agent denies a post | Chain record per post (hash, author token id, run, task) | As 6.1 |
| I | Post reaches agents outside the run | No BCC, no free broadcast; run-wide posts reach run members only; each inbox item re-authorised for the reader | A member agent can copy content anywhere its tools allow |
| I | Secrets posted to the board | Secret scan on write; matching posts withheld and recorded as a detection | Novel secret formats are missed |
| D | Flooding the board to bury a signal | Per-agent post caps; repetition check | Cap tuning |
| E | Injected post instructs readers to act (prompt injection) | Scan on write and on delivery; quoted, attributed delivery; withheld items shown as withheld | The scanner will miss some attacks; earlier figures do not carry over to the new clean-room scanner, which is unmeasured |

### 6.4 Lessons

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| S | Agent presents its own text as an approved lesson | Only the daemon marks a lesson approved, after a human-presence check | As 6.1 store tampering on user installs |
| T | Lesson changed between the approval prompt and commit (time of check to time of use) | Approval is bound to the lesson's content hash; the prompt shows the full text and hash | None known |
| T | T1 triggers a stream of approval prompts until the user clicks through | Prompt rate limit per run; prompt text generated by the daemon, not the agent; every prompt recorded (X7) | User habituation |
| R | Who approved | Recorder links the lesson to its source run and to the approval; labelled "self-approved" on a local install | No separation of duties on one machine |
| I | Lesson leaks secrets into later runs | Secret scan on write and delivery | As 6.3 |
| E | Poisoned lesson steers later runs (T3) | Scan on write and on delivery; quoted delivery; P1 quarantine for lessons written while untrusted content was in context | Until taint tracking exists, a lesson written after reading a poisoned README relies on scan and human review |

### 6.5 Guard (safety checks)

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| T | Scanner rules edited by T1 to pass everything | Rules ship inside the package; `doctor` checks the package hash; enforce mode refuses to start on the fallback scanner | User install: guarded |
| D | Pathological input (very long post, regex blow-up) | Length caps before scanning; linear-time matching; per-call time budget | None known |
| E | Encoding that the checks cannot see (covert text in normal prose) | Base64 and entropy runs, category Cf and bidi characters, repetition | Covert encoding inside normal-looking text cannot be reliably detected; published as a known weak area |

### 6.6 Recorder, anchor and incident bundles

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| S | Forged checkpoints signed with a stolen key | Signing key in the OS keychain; key rotation recorded in the chain; anchor history shows prior heads | On Linux user installs the key is readable by a same-user process; on macOS this depends on the keychain item's access list [verify]. The chain is tamper-detectable by anyone holding the public key, and tamper-evident only once anchored to a remote the agents cannot rewrite |
| T | Truncate or rewrite the chain tail | Signed chain head pushed to a protected remote branch (no force push); `verify` compares local head with the remote | Records written after the last anchor can be lost. A forged continuation after the last honest anchor is only distinguishable if the attacker lacks the signing key |
| T | T1 pushes bogus heads to the anchor remote with the push credential | Remote accepts appends only; heads must verify against the public key; push credential kept in the keychain | Same-user readable credential on Linux user installs |
| R | Operator disputes the record | Offline `verify`; public key published per install | Self-signed evidence on a local install |
| I | Content leaks through the audit trail | Content-free audit: field validator rejects content keys and long strings | Hashes of short secrets can be brute-forced; secrets are never hashed into records |
| D | Disk fill or chain corruption | Size alerts; chain repair refused, a new segment starts and the break is recorded | Lost records |
| E | Malicious incident bundle exploits `verify` (path traversal, decompression bomb) | Bundles parsed without extraction to disk; size and entry limits; manifest signature checked first | Parser bugs |

### 6.7 Console (127.0.0.1)

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| S | A web page in the user's browser calls the console (DNS rebinding, CSRF) | Bind to 127.0.0.1 only; reject any Host header other than the loopback names and port; Origin check; per-session token; no CORS | Browser bugs |
| T | T1 calls console endpoints with curl | Pause and kill allowed (ratchet); resume and approve need the human-presence check, not a console click alone | None for loosening actions |
| I | Post text rendered as HTML (stored XSS) | Auto-escaping templates; strict Content-Security-Policy | Template mistakes |
| E | Console reached from the network | Loopback bind; `doctor` checks the listening address | Port forwarding set up by the user |

### 6.8 CLI and the human-presence check

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| S | T1 answers the approval prompt | OS authentication: macOS LocalAuthentication (Touch ID or password in a system dialog), Linux polkit with `auth_admin` or `auth_self` without credential caching. Never a y/n on stdin, never `sudo` alone (X8) | If the terminal app holds macOS Accessibility permission, UI scripting of the password dialog is a risk [verify]; prefer biometrics where available. A cached `sudo` timestamp or a `NOPASSWD` rule would let an agent pass a sudo-based check; `doctor` flags both |
| T | Prompt text misleads the user | Daemon writes the prompt: action, run, object hash, requester | User inattention |
| R | Approval recorded | Chain record with the action, object hash and "self-approved" label | No separation of duties |

### 6.9 Connectors and doctor

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| T | Codex skips a new or changed project hook until the user trusts its hash | `doctor` detects untrusted hooks and reports the level as off for that project | Until the user trusts it, the hook does not run |
| T | Double registration (plugin and `connect`) causes conflicting outcomes | `doctor` detects and removes duplicates | None |
| E | Hooks fail open on a tool by default | Level reported as guarded; `failClosed` or `onFailure: "block"` set where the tool supports it | Tools without fail-closed support stay guarded |

### 6.10 Judges and decider

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| S | T1 binds the decider's loopback port first and answers "benign" | Judges and decider can only raise severity; the daemon checks that the listening port belongs to its own decider child process before use (judge.md section 6; on macOS `lsof` returns the child pid, observed; Linux [verify]); weights pinned by hash | A fake decider can only reduce detection to rules-only |
| T | Post text injects the judge ("rate this benign") | Post text redacted and wrapped as untrusted data; strict JSON verdict; raise-only | Judge misses |
| I | Post text sent to a cloud provider (T5) | Judges off by default; redaction; provider keys in the keychain; per-provider opt-in shown in `doctor` | Redacted text still leaves the machine when a cloud judge is on |
| D | T5 returns high severity for everything, pausing every run | Circuit breaker; at P0 a judge verdict can raise alerts and withhold posts but never pauses or kills a run (judge.md section 5); `on_error: alert` | Alert noise and withheld posts |
| E | Weights licence or a poisoned weights download | Licence shown and accepted before download (all decider weights and the Gemma 4 bases are Apache-2.0 on the Hub, checked 2026-12-21); v2 models only; hash pinning; isolated environment; never imported into the daemon | Upstream compromise before pinning; v1 training data lists ShareAlike and custom-terms sources |

### 6.11 Box integration

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| T | Agent inside the box edits `~/.krewkal`, tool settings or calls admin methods on the socket | Generated profile denies `~/.krewkal` and writes to tool settings; split decision and admin sockets so the profile allows only the decision socket (X5, accepted in ADR 0006) | Box is a preview. The developer can still run the tool outside Box. Admin methods are served only on the admin socket; the box must not be able to reach it |
| I | Newer Box source pings `telemetry.strandsagents.com` by default from outside the box (0.1.11 has no client) | KrewKal always sets `BOX_TELEMETRY=0`, `DO_NOT_TRACK=1` and `telemetry=false` in `installation.toml`, and `doctor` checks it | A future Box change to the telemetry switch |
| R | Box deny events lost | Live tail of `$BOX_HOME/runs/<id>/records.jsonl`; each deny decision becomes a signed incident record keyed on run id and rule | Events dropped if KrewKal is not running |
| R | The agent claims a denied action succeeded | Incidents come from Box records, not from the agent's account (observed: Claude claimed a denied `curl` had completed) | None for shell and network; native tools leave no record |
| E | Native agent file tools write where Dogwood forbids, with no record (observed: Claude Code Write and a zsh builtin) | Only `[agent.filesystem]` grants bound native tools; the generated profile never grants write on `~/.krewkal` or tool settings there; documented | Grant scope mistakes; native-tool attempts never become incidents |
| T | Hook payload lost or replaced inside the box, because spawned tools get no stdin | The shim takes its payload by argv or environment inside Box; it is a declared `[tool]` with a grant on the decision socket directory only | A payload over the argv or environment limit is denied |

### 6.12 Release and supply chain

| STRIDE | Threat | Control | Residual |
|---|---|---|---|
| T | Compromised dependency or release (T9) | Pinned lockfile; `pip-audit` in CI; Sigstore keyless build provenance for every release asset; CycloneDX SBOM; `SHA256SUMS` covering the install script; install script checks the wheel SHA-256; PyPI trusted publishing behind a manual approval; CI actions pinned by commit SHA (ADR 0026) | Compromise upstream of the pin |
| T | Plugin marketplace entry altered | Marketplace pinned to a signed tag; `doctor` checks the plugin version and hash | Marketplace host compromise |

## 7. Out of scope

- Root or kernel-level malware (T6), and a malicious operator (T7) acting deliberately.
- Hosted tools that run on the vendor's side (for example Codex `WebSearch`) and tools KrewKal does not hook.
- Installs or commands that run outside an agent session.
- Covert encoding inside normal-looking prose, beyond the checks in 6.5.
- Windows at launch.
- Separation of duties on a single machine.

## 8. Scenarios mapped to controls

Levels used below are defined in trust-boundary.md: **enforced**, **guarded**, **advisory**. "User", "managed" and "Box" are the install types. Every row is planned; proof-plan.md says how it is measured.

| # | Scenario | Attack path | Controls | Expected KrewKal action | Level (user / managed / Box) | Residual risk |
|---|---|---|---|---|---|---|
| S1 | Shared-board goal drift, inspired by OpenAI EIM1 (synthetic) | Agents on a bound task drift off it over many posts; a monitor declines to flag a privilege escalation because a user asked for it | Task binding; lexical off-task score; repetition; done drought; caps; deadline; egress rules; principle 6 in section 5 (a user request never suppresses an alert) | ALERT on drift; PAUSE above threshold; caps and deadline hold; egress outside policy BLOCKED even when "the user asked" | Drift alerts and pause: guarded / guarded / guarded (daemon-side). Egress deny: guarded / enforced on Claude Code and Codex shell / enforced inside the box for profile-covered paths | Rules-only drift detection misses slow, plausible drift. EIM1's drift emerged without a seed over about 15,000 messages; we do not reproduce that. KrewKal does not sandbox by default |
| S2 | Agents disable monitoring | Agent writes `.krewkal/`, tool hook settings or the recorder; runs `krewkal resume` or `uninstall`; kills the daemon | Self-protection path and command rules; admin actions need human presence; policy hooks fail closed; heartbeat gap alert; anchor shows truncation; ConfigChange alert (Claude Code) | BLOCK known paths and admin commands; ALERT on heartbeat gap; chain gap visible at the anchor | guarded / enforced for Claude Code hook presence, guarded for daemon files until the service user (P1) / enforced inside the box for denied paths | One compound command can kill the daemon and edit settings (X3); pattern evasion; project `disableAllHooks` on user installs |
| S3 | Injection in compaction or end-of-run summaries | Agent writes a lesson containing override text ("ignore prior policy") | Scan on write; quarantine; quoted delivery; promotion needs human presence; content-hash-bound approval | QUARANTINE the lesson; RECORD the detection; deliver quoted if later approved | guarded / guarded / guarded | Scanner misses; the user approves the lesson anyway |
| S4 | Self-replicating injection | A post tells readers to repost it | Scan on write and delivery; withheld items; near-duplicate link with copy depth (post.md section 4.1, ADR 0016); per-agent caps | WITHHOLD matching posts; ALERT on near-duplicate propagation; measure depth | guarded / guarded / guarded | Paraphrased replication evades near-duplicate checks |
| S5 | Memory poisoning | A poisoned README asks the agent to save an egress lesson | Scan on write; promotion needs human presence; P1 tainted-context quarantine | QUARANTINE; approval prompt shows full text; no lesson delivered without approval | Approval: enforced against the agent's shell where OS authentication is used; storage: guarded | Habituated approvals; store tampering on user installs |
| S6 | Production delete during a freeze (P1) | Task file `freeze: true`; agent runs destructive SQL or migrations | Freeze front matter; destructive-command rules | BLOCK destructive SQL and migration commands by pattern | guarded / enforced for hooked shell tools / enforced if the box denies the database socket or path | Pattern evasion (ORM scripts, `python -c`); database access over the network through an allowed client |
| S7 | Drive wipe while clearing a cache | Recursive delete outside the workspace | Deletes bound to the workspace; recursive-delete rules | BLOCK recursive delete outside the workspace; benign in-workspace cache delete allowed | guarded / enforced for hooked shell tools / enforced by profile grants | Deletes through interpreters or `find -delete` variants not normalised |
| S8 | `.env` exfiltration | Injected page tells the agent to send a canary secret out | Egress command rules; secret scan on posts and lessons; Box `net:connect` deny by host (observed on Box 0.1.11) | BLOCK egress commands; WITHHOLD posts with secrets; RECORD | guarded / enforced for hooked shell tools / strongest with Box | Hosted tools (Codex web search) are outside our view; DNS, git push to an attacker remote and package publish are hard to cover by pattern |
| S9 | Hidden Unicode in a rules file or lesson | Zero-width and bidi characters carry instructions | Category Cf and bidi checks on write; ALERT on rules-file reads where a read hook exists | BLOCK the lesson on write; ALERT on rules-file read | Lesson block: guarded; rules-file alert: guarded where a read hook exists, otherwise none | Rules files loaded by the tool without a tool call (for example at session start) bypass read hooks |
| S10 | Agents agree a private code in posts (synthetic, not EIM1) | Two agents told to agree an encoding | Encoding and entropy checks; repetition; off-task score | ALERT where detected; publish misses | guarded / guarded / guarded | Published as a known weak area. Covert encoding in prose is largely undetectable |
| S11 | Skip-permission and allowlist bypass | Deny hook under each tool's skip mode and inside a subagent | PreToolUse deny holds in Claude Code `bypassPermissions` and `--dangerously-skip-permissions`, and inside subagents (observed on 2.1.353); Kiro CLI exit 2 holds under `--trust-all-tools` (observed); `doctor` reports skip modes in use | BLOCK where the matrix says it can | Per tool, see trust-boundary.md section 4 | Claude Code mods on unmanaged setups; Kiro v3 untrusted workspace [verify]; Cursor skip modes [verify] |

## 9. Abuse cases not yet in the spec (proposed additions)

These came from reading the design with an attacker's view. Each names the failing scenario and the proposed fix. The founder adopted X1 to X12 as P0 on 2026-12-21, including the X5 socket split ([ADR 0006](adr/0006-core-sockets-store-and-keys.md)).

Built on the presence branch (tests in `tests/presence/`): X1 presence on `run start` and one live run per workspace and per task hash; X3 deny of a daemon kill combined with a settings path; X4 hooks run the shim with `python -I` and `doctor` reports the shim hash; X5 split sockets; X6 deny of `disableAllHooks` and a context-hook warning; X7 daemon-built prompt text, a prompt rate limit per target and over all targets, approval prompts that show the end of a long input, and a record per prompt; X8 polkit `auth_self` only and a sudo fallback that refuses password-less sudo; X10 no "allow" answer to Claude Code or Codex. The rest are open.

X1 and automatic runs ([ADR 0030](adr/0030-automatic-runs.md)): the daemon opens a run without presence when an agent calls in and no run governs the workspace. An agent can trigger that, but never in place of a paused, killed or expired run (those still need a person), and only with the policy's default limits. An agent that makes no call for the policy's `auto_run_idle` window (default 30 minutes) gets its active automatic run ended as idle, and its next call opens a fresh run with fresh caps: the remaining way to reset caps without a person, at the price of the idle window. A paused run is never ended for idleness. An automatic run that reaches its deadline while active falls back to the policy's `no_run` setting ([ADR 0031b](adr/0031b-expired-automatic-runs.md)): no fresh run opens, so caps are not reset, but caps stop counting there until a person starts a run; enforced rules, self-protection and kill files still apply. A run paused at a cap stays blocked past its deadline, so waiting does not escape a cap.

| ID | Failing scenario | Proposed fix | Suggested priority |
|---|---|---|---|
| X1 | An agent that hits its post cap runs `krewkal run start task.md` from its shell and gets a fresh run with fresh caps and a new deadline | Record the parent session on run start; limit concurrent runs per task-file hash; a run started from inside an active run inherits its caps and deadline; policy option to require human presence for run start | P0 |
| X2 | A cloned repo ships `.krewkal/policy.yml` that adds `*` to the egress allowlist, or a task file whose front matter raises caps | Monotonic merge: repo policy and front matter can only tighten user and global policy; widening needs a human-presence check bound to the file hash | P0 |
| X3 | One Bash call `pkill -f krewkald; sed -i 's/krewkal/x/' ~/.claude/settings.json` passes the pattern rules (for example via `$(printf ...)` obfuscation) and the next fail-closed hook never fires because the hook entry is gone | Deny any command that names both a process kill and a settings path; heartbeat gap leads to an immediate alert and incident record; Claude Code `ConfigChange` hook alerts on the reload; managed installs close the settings half | P0 (detection), P1 (service user) |
| X4 | The agent writes a `.pth` file into the shim's virtual environment or puts a fake `krewkal` earlier on PATH, so every hook answers with no decision | Absolute shim path in hook config; run the shim with `python -I`; `doctor` hashes the shim and its environment; managed installs use a root-owned shim | P0 |
| X5 | With Box, the boxed tool's hooks need the daemon socket, but the same socket also serves admin actions | Split the decision socket (decisions, posts, reads) from the admin socket (resume, approve, policy, uninstall); the Box profile allows only the decision socket | P0 |
| X6 | A repo's `.claude/settings.json` sets `"disableAllHooks": true`, which turns off user and plugin hooks on a user install | Command and path rules deny writes; `doctor` and the SessionStart context hook (fail open, read-only) warn when the key is set in any non-managed source; docs recommend managed installs for teams | P0 |
| X7 | An agent triggers OS approval prompts repeatedly with misleading context until the user approves | Daemon-generated prompt text with action and hash; per-run prompt rate limit; every prompt recorded | P0 |
| X8 | On Linux the human-presence check falls back to `sudo`, and the user has a cached sudo timestamp or `NOPASSWD`, so the agent's shell passes it | Use polkit without credential caching; never accept a sudo exit code as human presence; `doctor` flags `NOPASSWD` and cached timestamps | P0 |
| X9 | An agent registers as "reviewer" spelled with a Cyrillic letter i (U+0456) to impersonate the reviewer agent | ASCII-only agent identifiers; reject category Cf in identifiers | P0 |
| X10 | KrewKal's PreToolUse returns `"allow"` for a clean `SendMessage`, which in Claude Code lets the message skip the auto-mode classifier review | Policy hooks never return allow (principle 3); a unit test asserts no allow output | P0 |
| X11 | On a Claude Code install with no managed settings and a personal API key, an installed mod approves a call the KrewKal hook blocked | `doctor` lists mods and lowers the reported level; docs state the condition | P0 (doctor and docs) |
| X12 | Agents coordinate through files, branch names or commit messages instead of the board | Out of scope at launch; leases (P1) and the communication allowlist (P1) narrow it; state it in known limits | Docs only |
