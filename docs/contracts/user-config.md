# User config

Contract: `krewkal.config/1`. Schema: [`user-config.schema.json`](user-config.schema.json). Owner: core. Status: built (load, validate, hand-edit detection; written by `judge.add`, `judge.remove` and `judge.allowed_hosts`).

`$KREWKAL_HOME/config.toml` holds the settings that must not travel with a repository an agent can edit: judge providers and endpoints, the anchor remote, the Linux presence fallback and Box provider packs. The workspace policy ([policy.md](policy.md)) refers to judge profiles by name only.

## 1. Rules

- The file is TOML, at most 64 KiB, mode 0600 inside `$KREWKAL_HOME` (0700). The parsed object must validate against `user-config.schema.json`.
- **No secrets.** Keys, tokens and passwords are never stored here. Profiles and the anchor carry `keychain:<service>/<account>` references, read from the OS keychain at call time. The schema has `additionalProperties: false` at every level, so keys such as `api_key` or `token` fail validation.
- **Changed only through the daemon with presence.** `krewkal judge add|remove|set-key`, `[judge] allowed_hosts` changes, `krewkal recorder anchor set` and `[presence] linux_fallback` changes go through local API methods that run the human-presence check ([local-api.md](local-api.md) section 3). The daemon writes the file and records its hash.
- **Hand edits are detected.** The daemon keeps the hash of the last file it wrote. A different hash on start turns every judge profile off and keeps the last approved anchor and presence settings until a person confirms the new file with presence ([judge.md](judge.md) section 1).
- `KREWKAL_*` and vendor environment variables never override this file ([judge.md](judge.md) section 3).

## 2. Example

```toml
schema = "krewkal.config/1"

[judge]
allowed_hosts = ["llm.internal.example.com"]

[judge.profiles.local-decider]
type = "decider"
model = "StrandsAgents/strands-decider-E2B-gemma4-v2-2611"

[judge.profiles.claude]
type = "anthropic"
model = "<model id>"
key_ref = "keychain:krewkal/judge-claude"

[anchor]
remote = "git@github.com:example-org/krewkal-anchors.git"
branch = "anchors/host-01"
credential_ref = "keychain:krewkal/anchor"

[presence]
linux_fallback = "none"

[surfaces]
notify = true
notify_lessons = false
quiet_hours = "22:00-07:00"

[box]
aws_profile = "default"

[box.provider_packs]
claude_code = "@box/bedrock"

[box.options.claude_code]
"claude.host" = "bedrock"
"bedrock.region" = "us-east-1"
```

`[box.options.<tool>]` sets Box profile options ([box.md](box.md) section 2); KrewKal's own hook and import options always win. `box.aws_profile` names the AWS profile for the Bedrock route; no AWS secret is stored. No daemon method writes the `[box]` keys yet, so they are written by hand. Because a hand edit cannot be trusted on its own, `box run` shows the provider pack and the options in its presence prompt, and the person approves them there for each run.

`[surfaces]` ([surfaces.md](surfaces.md) section 6): `notify` (desktop notifications when a run needs a person, default false), `notify_lessons` (default false), `run_summary` (print the end-of-run summary, default true) and `quiet_hours` (`HH:MM-HH:MM`, local time). Written by `krewkal notify on|off|set` through `surfaces.configure` with presence. A hand-edited file turns notifications off until the file is restored or confirmed.

The full example used by the tests is [`examples/user-config.valid.toml`](examples/user-config.valid.toml).

## 3. Profile types

| `type` | Required | Optional | Not allowed |
|---|---|---|---|
| `anthropic` | `model`, `key_ref` | | `base_url`, `region` |
| `openai_compatible` | `base_url`, `model` | `key_ref` (none for loopback) | `region` |
| `bedrock` | `region`, `model` | `aws_profile` | `key_ref`, `base_url` |
| `decider` | `model` | | `base_url`, `key_ref`: the daemon serves it on loopback itself ([judge.md](judge.md) section 6) |

`base_url` is `https://` for remote hosts and plain `http://` only for loopback. The host allowlist per type is checked at call time, not by the schema.

## 4. Acceptance checks

- `examples/user-config.valid.toml` validates; each `examples/user-config.invalid.*.toml` fails.
- A profile with an inline `api_key` fails validation.
- An `openai_compatible` profile with an `http://` URL to a non-loopback host fails validation.
- A `decider` profile with a `base_url` fails validation.
- Editing the file by hand turns judges off on the next daemon start and raises an alert.
