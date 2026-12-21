# 2. Clean room and licence

Date: 2026-12-21

## Status

Accepted

## Context

- KrewKal's core is intended to be bundled by platform vendors and adopted by enterprises. That requires a permissive, well-understood licence and a clear record of where every piece came from.
- KrewKal's earlier code is proprietary. Its copyright holder can relicense it.
- An earlier internal guard package says its injection pattern families, base64 detector, audit hash-chain format and HMAC signer were derived from an unnamed third-party "source SDK". That origin could not be confirmed.
- The Strands Agents projects that we plan to reuse are Apache-2.0 and carry NOTICE files.
- MCP Agent Mail is MIT with a rider that grants no rights to named parties. Some earlier internal research read its source.

## Decision

1. This repository is licensed under Apache-2.0 (founder decision, 2026-12-21).
2. The four guard parts of unconfirmed origin are rewritten from scratch (founder decision, 2026-12-21). Implementers do not read the earlier implementation of those parts. Each is specified in `docs/contracts/` first.
3. Strands code may be reused with attribution in `NOTICE` and a row in `docs/PROVENANCE.md`. Strands Box and Strands Decider are run as separate programs, not bundled.
4. Agent Mail is a clean-room source: no source is read by implementers, and board features follow only the feature names in the product spec and public documentation.
5. Every pull request that brings in outside code or ideas updates `docs/PROVENANCE.md`.

## Consequences

- The guard and recorder need more design work up front, and detection quality must be re-measured on the rewritten scanner rather than carried over.
- Platform vendors can review a single provenance file before bundling.
- A planned CI check for copied identifiers and strings, and a counsel review of the Agent Mail process, are required before launch.
