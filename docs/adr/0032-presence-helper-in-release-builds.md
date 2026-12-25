# 32. The presence helper in release builds: hash-pinned pre-release, then Developer ID

Date: 2026-12-24

## Status

Accepted: approved by the founder, 2026-12-24. Changes the helper trust rule in [ADR 0009](0009-human-presence-implementation.md) and [human-presence.md](../contracts/human-presence.md) section 3.1, and adds a job to the release pipeline of [ADR 0026](0026-release-pipeline.md). Development builds and the start-time hash pin are not changed.

## Context

Every gated action (`init`, `approve`, `policy apply`, `run resume`, `run end`, `doctor --fix`) needs a presence check, which on macOS runs the `krewkal-presence` helper. Until now:

- `RELEASE_TEAM_ID` was `None`, because the project has no Apple Developer ID yet;
- `is_dev_build()` is true only when `"dev"` is in the version, so a tagged release is not a development build;
- a release build with no team refused every helper.

So any release, including a release candidate for the trial, refused every helper, and `init` and `approve` failed on every Mac. The helper was also compiled on the person's machine with `swiftc`, so no two installs had the same binary and a release could not pin one.

Two things are needed: a way to ship now, without an Apple account, that does not open the door to any unsigned helper; and the signed path ready to switch on the day the founder has the account.

## Decision

The helper's trust is one of four modes, worked out in this order (`MacOSProvider.trust_mode`):

1. **`dev`**: the version contains `dev`. Unchanged: an ad-hoc or unsigned helper is accepted and `doctor` warns "development build: unsigned helper accepted". The helper is compiled locally, as before.
2. **`signed`**: `RELEASE_TEAM_ID` is set in `macos_auth.py`. The helper must pass `codesign --verify --strict` and the requirement `anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = "<team>"`: a Developer ID Application certificate, issued under Apple's Developer ID intermediate, for that team. The two certificate fields are new and make the check stricter than before: a Mac App Store, Apple Development or ad-hoc signature from the same team no longer passes. A team id that is not ten upper-case letters or digits refuses every helper. A set team always wins over a pre-release pin, so turning signing on closes the unsigned path in the same change.
3. **`prerelease`**: no team, and the wheel carries a pre-release manifest. The release workflow builds the helper in CI from the Swift source in the repository (a universal arm64 and x86_64 binary with an ad-hoc signature), and puts it in the wheel with `helper.json`: `{"mode": "prerelease", "sha256": ..., "source_sha256": ...}`. The daemon installs that exact binary into `$KREWKAL_HOME/bin` instead of compiling one, and accepts a helper only if its SHA-256 equals the pinned hash. The pin counts only when the manifest says `prerelease`, the hash is 64 lower-case hex digits, and `source_sha256` matches the Swift source shipped in the same package. Any other unsigned helper, including one compiled locally from the same source, is refused. `doctor` warns and `init` prints, before the presence prompt and in its summary: "pre-release: unsigned helper, hash-pinned (sha256 ...)". `init --json` carries it as `presence_helper`.
4. **`unconfigured`**: a release with neither. Every helper is refused, as before, and `doctor` and `init` say so.

The start-time pin is unchanged in every mode: the daemon hashes the helper when it starts and refuses a helper that changed afterwards. In a release, the next daemon start puts the bundled helper back if the file in `$KREWKAL_HOME/bin` no longer matches it.

**Release workflow.** A new `helper` job on macOS runs `release/build-presence-helper.sh` and then `release/check_presence_helper.py`, which builds the same provider a release daemon builds and fails the release if the released code would refuse the helper. The wheel build waits for it, runs the tests on a clean checkout, then copies the helper and manifest into the git-ignored `src/krewkal/core/presence/macos/release/` and builds; hatch's `artifacts` setting puts them in the wheel (not the sdist). The build job checks that the wheel's helper hashes to the manifest's value.

- Without the `APPLE_TEAM_ID` secret the job builds in pre-release mode. If `RELEASE_TEAM_ID` is set in the code but the secret is missing, the job fails: that wheel would refuse every helper.
- With `APPLE_TEAM_ID`, every other Apple secret must be present and `RELEASE_TEAM_ID` must equal it, or the job fails. The certificate goes into a temporary keychain that is deleted at the end; the helper is signed with hardened runtime and a secure timestamp, identifier `dev.krewkal.presence`, and submitted to Apple's notary service with an App Store Connect API key. Anything other than `Accepted` fails the release. A bare binary cannot be stapled; Gatekeeper looks the ticket up online.
- The six Apple secrets are named in the workflow and reach only that one build step. Every other job, the PyPI upload included, still uses no stored secret.

The founder's steps for the signed path are in [docs/release.md](../release.md), "Signed presence helper".

## Consequences

- A release candidate can be installed and used on a Mac today: `init`, `approve` and every other gated action work with the shipped helper.
- What the pre-release mode trusts: the release workflow and the GitHub runner that built the helper, and the wheel that carries its hash. It does not prove who built the binary the way a Developer ID signature and notarisation do, so it is labelled wherever the person looks (`doctor`, `init`) until signing is on.
- Someone who can replace files in the installed package can replace the manifest, but they can already replace the Python code that reads it, so the pin adds no new way in. Someone who can write `$KREWKAL_HOME/bin` can no longer swap in their own helper in a release: in pre-release mode the hash would not match, in signed mode the signature would not.
- A release installed from the sdist, or a wheel built locally, has no bundled helper and no pin, so it compiles a helper and refuses it, and `doctor` says why. Use the published wheel.
- Turning on signing is one code change (`RELEASE_TEAM_ID`) plus six repository secrets; the next tag ships a signed, notarised helper and pre-release mode is closed in that release.

## Tests

`tests/presence/test_presence_release_modes.py`: pinned hash accepted; wrong hash refused; malformed or mismatched manifests give no pin; signed path accepts the release team and refuses another team and an unsigned helper (through a stand-in `codesign` that checks the requirement's team); a set team closes the pre-release path; the requirement names both Developer ID certificate fields and rejects a malformed team id; development builds behave exactly as before; a release with neither refuses every helper; a release installs the bundled helper and never compiles one, and puts it back when it changed; `doctor` and `init` print the pre-release label and say nothing for a signed helper. `tests/release/test_release_files.py` checks the workflow: the Apple secrets are only in the helper build step, the wheel build waits for the checked helper, and the wheel carries it.
