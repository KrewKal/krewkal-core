# 6. Core: split sockets, encrypted store, keys and run rules

Date: 2026-12-21

## Status

Accepted

## Context

Phase 1 builds `src/krewkal/core` and the run object. Several decisions were open or only proposed in phase 0:

- Threat model X5: with Box, the boxed tool's hooks need the daemon socket, and a single socket also serves admin methods.
- The spec asks for encryption at rest for content, with the key in the OS keychain and a loud, explicit opt-in for a file fallback. The earlier KrewKal agent kept a device key in a 0600 file.
- Threat model X1 (fresh run to reset caps), X2 (repository files widening limits), X7 (prompt fatigue) and X9 (look-alike agent names) touch run start, agent registration and presence.
- The daemon serves several connections at once, and a presence prompt can take up to 120 s.

## Decision

1. **Two sockets (X5).** `run/krewkald.sock` is the decision socket for `shim`, `mcp` and `sdk`. `run/krewkald-admin.sock` is the admin socket for `cli` and `console`. A method is served on a socket only if its "Who" column lists a kind of that socket, and the declared kind must belong to the socket. Both sockets are bound under umask 0177 so they are 0600 from creation, in the 0700 `run/` directory, and every connection passes the peer-uid check before a byte is read. `local-api.md` section 1 is updated.
2. **Store encryption.** One 32-byte data key per KrewKal home, held in the OS keychain through the `keyring` package. HKDF-SHA256 derives a field key and an index key from it. Content fields (run objects, approved policies, post and lesson bodies) are AES-256-GCM with a 1-byte version, an 8-byte key id and a 12-byte random nonce; the associated data binds each ciphertext to its table, column and row. Opening the store with another key fails before anything is read (`WrongKeyError`).
3. **Blind search index.** FTS5 stores keyed hashes (HMAC-SHA256, index key) of lowercase words, not words. Search hashes the query terms the same way. This hides the text but still shows which rows share a term and how often; stemming and prefix search are not available. This is accepted for P0.
4. **File fallback only by opt-in.** With no keychain backend, the daemon refuses to start unless `--insecure-file-keys` is given. Then keys are 0600 files under `$KREWKAL_HOME/keys/` (0700), and a warning naming the risk is printed on every start. A key file readable by group or others is refused.
5. **Key ids per home.** Keychain accounts carry a 12-hex tag of the resolved home path, so a second home (for example a test home) never shares keys. Tests use an in-process backend or the `keyring` null backend; the one optional test against the real keychain uses the service name `dev.krewkal.test` and removes its item.
6. **Device identity and recorder key.** Both are Ed25519 keys in the keychain. Signing-key rotation is a hook: core creates the new key and keeps it as pending, the recorder's callback writes the key entry, `key.rotated` record and rotation checkpoint, and only then does the new key become current. A failing callback leaves the old key current. Data-key rotation re-encrypts every field and rebuilds the index in one transaction, with the same pending-key recovery.
7. **Run rules.**
   - Start needs presence (founder default; headless CI gets its own ADR). The prompt text is written by the daemon and lists the resolved title, task hash prefix, deadline, scope, egress, freeze, caps, clamps and widenings. The run start record carries the requesting process id.
   - X1: one live run per workspace and one per task-file hash.
   - X2: built-in ceilings, then policy `limits` (lower only), then task front matter (clamped); egress must be covered by `egress.permitted`; scope must lie inside the policy scope; freeze can only be turned on; extra channels are shown as widenings in the prompt.
   - X7: at most 3 presence prompts per 60 s per target; further requests fail with `presence_failed` and `reason: rate_limited` without a prompt. Every attempt is recorded, and an unrecordable attempt is refused.
   - X9: agent identifiers are 1 to 128 printable ASCII characters with no spaces.
   - Kill files are latched; the per-run kill file is written before the state change. Deadlines are checked lazily on every call and by a 0.5 s timer.
   - Records for a safer state (pause, kill, end) never block the transition; records for start are required.
8. **Threading.** The store uses one SQLite connection behind a re-entrant lock. Presence prompts run without the lock; start and resume check again after the prompt.
9. **Schemas at run time.** The daemon validates against the contract schemas with `jsonschema`. A wheel carries `docs/contracts` as `krewkal/_contracts`; a source checkout reads `docs/contracts`.
10. **Methods owned elsewhere** register handlers with the daemon. A listed method without a handler fails with `method_not_found` and `planned: true`, which policy paths treat as deny.

## Consequences

- A Box profile can allow the decision socket and deny the admin socket by path. Admin methods are unreachable from a box that cannot reach the admin socket.
- A same-user agent can still connect to the admin socket on a user install and can make a prompt appear, but cannot answer it; the rate limit bounds how often.
- A stolen store file without the keychain item reveals ids, hashes, states and timestamps, not content. A file-fallback install protects nothing against same-user processes, and says so.
- Per-request time limits in local-api.md section 2 are enforced by clients; the daemon enforces an idle limit per connection.
- `runs/<run_id>/workspace` records the workspace root so the hook shim can match a workspace kill file without the daemon.

## Amendment: short socket directory (2026-12-24)

**Context.** A long `HOME` (containers, CI runners, nested test homes) made `$KREWKAL_HOME/run/krewkald-admin.sock` longer than the `AF_UNIX` path limit (104 bytes on macOS, 108 on Linux). `init` then could not start the daemon, and every client failed with `AF_UNIX path too long`.

**Decision.** When the admin socket path under the home would exceed 103 bytes, only the two sockets move to a short per-home directory: `$XDG_RUNTIME_DIR/krewkal/<tag>/` when `XDG_RUNTIME_DIR` is an absolute 0700 directory owned by this user, otherwise `/tmp/krewkal-<uid>/<tag>/`, where `<tag>` is 12 hex characters of the SHA-256 of the home path. A home whose path fits keeps `run/` exactly as before.

- Both levels are created 0700 one at a time (never with `parents=True` modes) and checked with the same rule as `run/`: a symbolic link, another owner, or any group or other permission bit is refused and the daemon does not start. A directory someone else made first under `/tmp` is therefore refused, not used.
- The sockets keep their names, the 0600 umask at bind time, the peer-uid check and the split of client kinds. Nothing else moves: the pid file stays in `run/`, which is still checked.
- The hook shim, the CLI, the MCP server and the Box profile all compute the path with the same standard-library function (`socket_dir_for`), so the shim's fast path gains no imports beyond `hashlib`, and only for long homes.
- The generated Box profile denies the short directory to the agent, as it denies `$KREWKAL_HOME`, and grants the hook tool the decision socket's directory with the admin socket denied by path.
- Self-protection guards the short directory's parent exactly as it guards `$KREWKAL_HOME` (writes, reads and shell commands that name it are blocked), so an agent cannot remove the decision socket and bind its own in its place. This keeps the protection the sockets had under `run/`; it adds no new rule.
- The daemon removes the short directory when it stops; `doctor` shows its path and checks its ownership.

**Consequences.** On a long home, the daemon and its clients must see the same `XDG_RUNTIME_DIR` (set or unset). Linux user services and login sessions both get it from systemd; macOS and most containers have none, so both sides use `/tmp`. Another local user can create `/tmp/krewkal-<uid>` first and so stop KrewKal from starting for that home (denial of service, refused with a clear error), but cannot get a socket of theirs used. Threat model X5 notes this.
