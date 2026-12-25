# Human presence

Contract: `krewkal.presence/1`. Owner: core. Status: built ([ADR 0009](../adr/0009-human-presence-implementation.md)); no automated test shows a real OS prompt.

Some actions lower KrewKal's protection or make something last. They need proof that a person at the machine agreed, in a form an agent's shell cannot supply. KrewKal uses the operating system's own authentication prompt for this. It never accepts a typed "y" on stdin, an environment variable, a flag or a file as approval.

On a local install the person approving is usually the person who started the run, so every approval is a **self-approval**. Records and exports label it that way, and audit-evidence docs say a local install gives no separation of duties.

## 1. Actions that need presence

| Action | Why |
|---|---|
| `run start` | a new run brings a new deadline and fresh caps; it also ends an active automatic run in the workspace (ADR 0030) |
| `run resume` | lifts a pause |
| `run end` of a paused run (`run_end_paused`) | lifts a pause: after a normal end the workspace has no run (ADR 0020) |
| `run end` of an active run (`run_end`) | lifts the run's caps, deadline and rules: after a normal end the workspace has no run (ADR 0028) |
| `approve <approval_id>` (Confirm) | lets a blocked call through |
| `approve <lesson_id>` (promote) | a lesson reaches every later run |
| `policy apply` | changes rules; also `run auto on` and `run auto off`, which set `auto_run` and apply the policy (ADR 0030) |
| `connect`, `disconnect`, `doctor --fix`, `uninstall` | change hooks |
| `judge add`, `remove`, `set-key`, `decider install`, `[judge] allowed_hosts` changes | change where post data goes |
| `box run` | starts a tool with a generated profile |
| `export --scrub none` | unscrubbed content leaves the store |
| `recorder rotate-key`, `recorder anchor set` | change the evidence trail |
| `init` | creates keys and the first policy |
| `notify on`, `off`, `set`; `statusline install`, `remove` (action `surfaces_change`, [ADR 0025](../adr/0025-value-surfaces.md)) | change what KrewKal tells the person, and Claude Code's settings |

Pause, kill, status, verify, scrubbed export and doctor without `--fix` never need presence.

**Automatic runs need no presence** ([ADR 0030](../adr/0030-automatic-runs.md), approved by the founder on 2026-12-23). When an agent calls in to a workspace whose applied policy has `auto_run` on and no run governs it, the daemon opens a run itself. This is not a `run start` in the sense above: it never replaces a paused, killed or expired run (those still need a person), and its limits are exactly the policy defaults, so it only adds the policy's rules and caps to calls that would otherwise get `no_run`. The daemon also ends an active automatic run that went idle, which needs no presence for the same reason a timer expiry does not. Ending an automatic run with `run end` needs presence like any other end.

The list is fixed in code. The policy cannot remove items from it.

## 2. Flow

1. The CLI or console calls the local API method ([local-api.md](local-api.md)). The caller cannot pass a presence result.
2. The daemon builds a **prompt summary**: the action, its target (run id, approval id, lesson title, tool), the key facts (for `run start`, the resolved task summary; for an approval, the tool, the agent and a 200-character input summary), and the requesting client kind and peer pid.
3. The daemon runs the platform check (section 3) and waits up to 120 s.
4. On success, it creates a single-use grant bound to SHA-256 over the canonical JSON of the request, valid for 60 s, and performs the action. On failure or timeout, nothing changes.
5. Every attempt writes a `presence.checked` record: action, method, result (`ok`, `cancelled`, `failed`, `unavailable`, `timeout`), os user, and the request hash. Never the prompt text.

An agent can make the daemon show a prompt (it can call the API). It cannot answer one. A prompt the person did not expect is a signal; the console's Alerts page lists every presence request with its requesting pid.

## 3. Platforms

### 3.1 macOS

- Apple's LocalAuthentication framework, `LAContext.evaluatePolicy` with `LAPolicy.deviceOwnerAuthentication` (Touch ID, Apple Watch or the account password).
- Called from a small helper `krewkal-presence` (Swift, signed and notarized in release builds) that the daemon launches in the person's GUI session and talks to over a pipe. The reason string shown by macOS is the prompt summary, cut to fit.
- The daemon checks the helper before use (ADR 0032). A development build accepts an unsigned helper, which `doctor` reports. A release with `RELEASE_TEAM_ID` set accepts only a helper signed with that team's Developer ID Application certificate. A release built before signing is set up (pre-release mode) ships the helper its release workflow built and accepts only that one, by the SHA-256 pinned in the package; `doctor` and `init` report "pre-release: unsigned helper, hash-pinned". A release with neither refuses every helper.
- The daemon must run inside the person's GUI login session (a LaunchAgent). Over SSH with no GUI session, the method is `unavailable`.

### 3.2 Linux

- polkit: the daemon runs `pkcheck --action-id dev.krewkal.presence.<action> --process <daemon pid> --allow-user-interaction`. The action file installed by the package sets `allow_active`, `allow_inactive` and `allow_any` to `auth_self`, so the person's own password is required each time. KrewKal never uses `auth_self_keep` or `yes`.
- A polkit authentication agent must be running in the session (desktop sessions have one). On a headless machine without an agent, the method is `unavailable`.
- sudo fallback, only if the person has turned it on in user config (`[presence] linux_fallback = "sudo"`, itself set with polkit): the daemon runs `sudo -k` then `sudo -v` on the controlling terminal of the CLI that made the request, found through the peer pid. It refuses if that process has no controlling terminal, and it refuses with `presence_failed` if `sudo -k; sudo -n true` succeeds, because then `sudo` needs no password (`NOPASSWD`) and an agent's shell could pass the check (threat model X8). This is weaker than polkit and `doctor` says so.

### 3.3 Not available

If no method is available, every action in section 1 fails with `presence_required` (CLI exit 4). There is no fallback to a typed confirmation. Headless CI runs are a P1 mode with their own ADR.

## 4. Acceptance checks

- On macOS, `krewkal run resume` from a process without a GUI session returns `presence_required`.
- A test that writes "y" to the CLI's stdin cannot complete any section 1 action.
- A cancelled prompt leaves the run paused and writes `presence.checked` with `cancelled`.
- A grant is used once: replaying the same request after success prompts again.
- The polkit action file in the package uses `auth_self` for all three settings.
- With the sudo fallback on and a `NOPASSWD` rule for the user, every section 1 action fails with `presence_failed`.
