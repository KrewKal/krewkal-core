# 9. Human-presence implementation and test mode

Date: 2026-12-21

## Status

Accepted

## Context

- human-presence.md requires proof that a person at the machine agreed, in a form an agent's shell cannot supply, for a fixed list of actions (run start, resume, approve, and others).
- Founder default: presence is required for `run start`; a headless CI mode comes later with its own ADR.
- Automated tests must drive presence-gated paths without a person, and that ability must not become a bypass for agents.

## Decision

1. **macOS.** A small Swift helper (`src/krewkal/core/presence/macos/krewkal_presence.swift`) calls `LAContext.evaluatePolicy(.deviceOwnerAuthentication)`. It is compiled with `swiftc` at install time into `$KREWKAL_HOME/bin/krewkal-presence` (0700) and ad-hoc signed. It reads the daemon-generated reason on stdin and prints one word; only a completed evaluation prints `ok`. The daemon pins the helper's SHA-256 at start, checks its signature (release builds require the KrewKal team; development builds accept ad-hoc, which `doctor` reports), and requires a GUI login session.
2. **Linux.** `pkcheck` for the daemon's pid with `--allow-user-interaction`. The packaged action file (`dev.krewkal.presence.policy`) sets all three implicit defaults to `auth_self`; the daemon refuses an installed action that does not. The opt-in sudo fallback needs the requester's controlling terminal, refuses when `sudo -k -n true` passes (NOPASSWD, X8), and removes sudo's timestamp afterwards.
3. **Daemon rules, platform independent.** The prompt text is built by the daemon from the request (action, target, key facts, client kind, peer pid, request hash prefix), ASCII, at most 400 characters. At most 6 prompts in 5 minutes (a starting value, unmeasured), one prompt at a time (X7). A success creates a single-use grant bound to the request hash and valid for 60 s. Every attempt writes `presence.checked` without the prompt text.
4. **Never a typed answer.** No code path reads y/n from stdin, an environment variable, a flag or a file as approval. The Strands `Confirm` default of accepting "y" is deliberately not reproduced.
5. **Test mode** returns a scripted result only when all hold: `KREWKAL_TEST_PRESENCE` names a result; `$HOME` is not the account's home from the password database; the KrewKal home is inside `$HOME` and inside the system temporary directory; and `$HOME/.krewkal-test-presence` is a 0600 file owned by the user holding the SHA-256 of that KrewKal home. Checks in this mode are recorded with method `test`, and `doctor` reports it.

## Consequences

- An agent can make the daemon show a prompt but cannot answer it. Repeated prompts are rate-limited and recorded.
- Test mode cannot apply to the person's real home: rule 2 fails for any daemon whose environment has the real `$HOME`, and hooks written by `connect` point at the real home.
- An agent that replaces the daemon at the socket path can answer anything; that is outside what presence protects and is covered by heartbeat gaps and the anchor (ADR 0003).
- The macOS helper needs the Xcode command line tools at install time until release builds ship a signed, notarized binary.
