# 15. Box integration and judges

Date: 2026-12-21

## Status

Accepted. Builds the Box integration ([box.md](../contracts/box.md)), the judge adapters and the local decider ([judge.md](../contracts/judge.md)). Changes box.md, judge.md, [local-api.md](../contracts/local-api.md), [hook-events.md](../contracts/hook-events.md), [user-config.md](../contracts/user-config.md) and its schema, [recorder.md](../contracts/recorder.md), [cli.md](../contracts/cli.md), [trust-boundary.md](../trust-boundary.md), [proof-plan.md](../proof-plan.md) and [STATUS.md](../STATUS.md).

## Context

The spikes ([ADR 0014](0014-contract-edits-from-live-spikes.md)) checked Box 0.1.11 and the decider with test hooks and hand-written profiles. Building `krewkal box run` and running it live on this Mac with Claude Code on Bedrock, the KrewKal shim and a real daemon showed more places where the contract's first design does not work on Box 0.1.11. Where the live run and the contract disagreed, the run wins.

Live facts found while building (all on Box 0.1.11, macOS 15.7, Claude Code 2.1.353):

1. **The Box home cannot sit inside `$KREWKAL_HOME`.** The profile denies `$KREWKAL_HOME` to the agent, and the agent must exec the box shell from `<box home>/runs/<id>/box/bin`, so the box never starts ("operation not permitted"). A Box home or workspace under `/tmp` fails containment setup ("grant is too broad: /private/tmp").
2. **Paths under the operator's home must be written `~/...`** in Dogwood `like` patterns, or the profile is refused.
3. **Profile names are cut** in run folder names (`kk-claude-7b7f3-<id>` for `kk-claude-7b7f3a6c`). Each run folder has a `profile-name` file, which is the reliable link.
4. **Box will not copy a file from its own home**, and a profile cannot add a second `[[storage.hooks]]` row for Claude's settings file (the pack already has one, even when its option is off). A `[[storage.files]]` copy of a settings file arrives with its `hooks` key removed.
5. **Claude Code hooks can be passed on the command line**: profile `agent-args = ["--settings", <json>]` comes after the pack's own `--settings`, and Claude Code uses the later one. Hooks in exec form (`{"command": "bash", "args": ["-c", ...]}`) run through the box shell, which is how Box's own import writes them.
6. **A declared tool is matched by its full command prefix.** The box shell runs `<python> -I <launcher> ...` only if the tool's `command` is exactly `[<python>, "-I", <launcher>]`; a name lookup (`krewkal-hook ...`) is "command not found".
7. **A tool needs `read` and `write` on the socket's folder** to connect to a Unix socket; a `write_file` grant on the socket alone is refused (EPERM). `deny` on the admin socket inside that folder holds (EPERM).
8. **Python needs `list` on the folder that holds the package** to import it. Without it the shim died with an import error, exit 1, and Claude Code ran the tool anyway: exit 1 is a non-blocking hook error.
9. **`box telemetry` does not exist in 0.1.11** ("unrecognized subcommand").
10. **`HF_HUB_OFFLINE=1` serving works** after install (the spike had not tested it): the decider served in 43 s including re-hashing 14 GB of weights.

## Decision

### Box

1. **Box home** is a sibling of `$KREWKAL_HOME`: `<parent>/<name>-box`, mode 0700, at most 60 characters, never inside `$KREWKAL_HOME` and never inside the workspace. `installation.toml` there always has `telemetry = false`; other keys are kept.
2. **Two folders per profile.** `<box home>/profiles/kk-<tool>-<8 hex of the run id>/` holds `profile.toml` and `krewkal.dw` (Box reads policies only from there and refuses writes to its own home). `$KREWKAL_HOME/box/profiles/<same name>/` holds the shim launcher and a readable copy of the Claude settings. Generation is a pure function of the run's task, approved policy and user config; the hash covers both folders.
3. **What the profile says.** `[agent.filesystem] deny` lists `$KREWKAL_HOME`, `<workspace>/.krewkal` and folders before the first wildcard of `path` read rules outside the workspace. `krewkal.dw` forbids every file action on `$KREWKAL_HOME`, changes to `<workspace>/.krewkal`, changes to the tool settings folders in the workspace and the home (`.claude`, `.claude.json`, `.codex`, `.cursor`, `.kiro`), writes outside a narrowed `scope.write`, and each enforced `path` rule. Egress is one public route per run host; wildcard hosts stay denied (Box routes take no wildcard). With `@box/bedrock` and an `aws_profile`, `[egress.bedrock] secret.ref = "aws://<profile>"`. KrewKal's Claude options (`import-hooks`, `import-mcp`, `import-env`, `import-settings` all false) override the person's.
4. **The shim tool** is `[tool.krewkal-hook] command = [<real python>, "-I", <launcher>]` with `read` on the Python installation, the `krewkal` package and the launcher, `list` on the package's parent, `read` and `write` on `$KREWKAL_HOME/run`, `deny` on the admin socket, and a `shell:spawn` permit on the interpreter path. The launcher exits 2 on the policy path if KrewKal cannot be imported (fact 8).
5. **Hooks for Claude Code** go in `agent-args = ["--settings", <json>]`: PreToolUse (policy), PostToolUse (observe), SessionStart (context), each `bash -c '<python> -I <launcher> claude_code <event> --home <home> --path <path> --payload "$(cat)"'`. Hooks are not wired for Codex and Kiro CLI inside Box yet; their runs get the Box policy only, and the profile notes say so.
6. **Shim transport.** `krewkal hook` takes `--payload <json>` or `--payload-env <NAME>`; with either, stdin is not read. The 1 MiB limit applies. Outside Box, connectors keep stdin: a large argv can fail to start, and Claude Code would read that as a non-blocking error.
7. **`box.run` returns a launch spec** (`argv`, `env`, `cwd`, profile, hash, notes) instead of starting Box in the daemon: the agent tool is interactive and belongs in the person's terminal. The CLI runs it with the returned environment. The daemon runs presence, the checks, writes the profile, records `tool.connected` with the profile hash, Box version and telemetry state, and starts a live tail.
8. **Telemetry check.** The child environment must have `BOX_TELEMETRY=0`, `DO_NOT_TRACK=1` and KrewKal's `BOX_HOME`, and `installation.toml` must say `telemetry = false`; then `box telemetry status` must report off. A build without the command (0.1.11) is accepted as `no-client`; any other failure refuses with `box_telemetry_on`.
9. **Ingest.** The daemon tails every `records.jsonl` whose run folder's `profile-name` matches, every 0.5 s, until the run ends or the CLI's final `box.ingest`. Each deny is keyed on the Box run id and the record's span id, so the tail and a later `box ingest` never write a record twice (the key state is a 0600 file per run). Permits are counted; malformed lines raise one alert per ingest call. `box.ingest` with a `records_path` accepts only files inside the Box home's `runs/`.
10. New local API errors: `box_missing` (1021), `box_unsupported_platform` (1022), `box_no_pack` (1023), `box_telemetry_on` (1024).

### Judges

11. **Anthropic** uses the Messages API with `anthropic-version: 2026-10-21` and `output_config.format` (a JSON schema for the verdict); the one text block is parsed whole. Forced `tool_choice` is not used: current models reject it. **Bedrock** uses Converse with a forced verdict tool through `boto3` (optional extra `krewkal[bedrock]`, imported only for Bedrock profiles), endpoint pinned to the region's runtime host, `proxies={}`, one attempt, 5 s timeouts, the configured AWS profile, and a public-address check before the call. Models that reject forced tool use cannot be Bedrock judges yet. **openai_compatible** uses `response_format: json_object`.
12. **Standard-library HTTP** for everything except Bedrock: `http.client`, TLS with verification, a non-loopback host resolved once and refused if any address is private, loopback, link-local, reserved or multicast, then connected by address with the certificate checked against the name. No redirects, no environment proxies, 1 MiB response limit.
13. **Service rules** as in judge.md section 5: final severity is the maximum; medium raises an alert, high also withholds; errors keep the rules result, write `judge.error` and an alert, and show `judge="pending"`; the breaker opens after 5 errors for 60 s with one trial call. Records carry profile, verdict, severity, confidence, latency, provider and model, never the post or the reason.
14. **Config changes** (`judge.add`, `remove`, `set_key`, `allowed_hosts`) use the presence action `judge_change`, write `config.toml` through the existing validated writer, keep its hash, and record `tool.connected` with `krewkal.judge.config_sha256`. Keys go to the OS keychain under the profile's `key_ref`. `KREWKAL_JUDGE_*`, `KREWKAL_*_API_KEY`, `KREWKAL_*_BASE_URL` and `KREWKAL_*_MODEL` in the daemon's environment raise the `judge_env_refused` alert at start and are never read.
15. **Decider install** runs in the daemon in the background after presence and a typed `accept`; `judge.decider_status` reports progress and the result. `uv venv`, then `uv pip install --require-hashes -r decider-requirements.lock` (shipped in the package, generated by `uv pip compile --universal --generate-hashes` for `strands-decider==0.5.0`), then the venv's own `huggingface_hub` downloads (and resumes) the weights; every file is hashed into `decider.lock.json`. Only the E2B v2 model is offered. On a Mac below 24 GB the install refuses.
16. **Decider serve** passes `--revision <locked commit>`, re-hashes the weights first, polls `/health` for up to 120 s, and checks the port owner (`lsof` on macOS; `ss` on Linux, unverified). It stops after 30 idle minutes.

## Consequences

- `krewkal box run claude` works end to end on this Mac (evidence in `proof/live/box-2026-12-21/`): KrewKal's hook decided every Bash call inside the box, Box denied the read of `~/.krewkal` and the request to example.org, and each Box deny became a signed `box.denied` record and an incident in a chain that verifies offline.
- Native file tools are still outside Dogwood. KrewKal adds no write grant on its home or on tool settings, but Box's own workspace grant lets Claude's Write tool change `<workspace>/.claude/settings.json`; only box-shell writes there are denied and recorded. The hooks passed on the command line cannot be changed by the agent for that run.
- Box incidents are not yet bundled automatically and the chain head is not pushed to the anchor on each one; both wait for the recorder's export and anchor handlers.
- The Linux port-owner check, the Codex and Kiro hook wiring inside Box, Box newer than 0.1.11 (stdin, `box telemetry`), and the hand-edit confirmation flow for judges (`judge list` with presence) are open.
