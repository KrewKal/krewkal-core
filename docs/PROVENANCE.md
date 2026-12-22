# Provenance

This file records where every piece of code, design idea and text in this repository comes from, under what licence, and what rules apply to it. It is updated in the same pull request that brings material in. `NOTICE` carries the attribution text that licences require; this file carries the detail.

Status at this commit: the repository contains scaffolding, design contracts and the core package. Code adapted from KrewKal's own earlier agent is listed in section 3b. No third-party code has been copied in. Section 3a lists the outside ideas the contracts adopt.

## 1. Sources

| Source | Licence | Owner | How it may be used here | Status |
|---|---|---|---|---|
| KrewKal's own earlier code (agent, hub, harness and an earlier internal guard package) | Proprietary today, relicensed to Apache-2.0 by the copyright holder for this repository (founder decision, 2026-12-21) | KrewKal | Reused with fixes, except the parts listed in section 2 | Agent code adapted in core (section 3b) |
| Strands Agents projects (`harness-sdk`, `stash`, `agent-sop`, `evals`, `ai-functions`, `harness-optimizer`, `benchmark-harnesses`, `extension-template`) | Apache-2.0 (LICENSE and NOTICE present in each repo, checked 2026-12-21) | Amazon.com, Inc. or its affiliates | Code or ideas reused with attribution in `NOTICE` and a row in section 3 | Nothing copied yet |
| Strands Box | Apache-2.0 | Amazon.com, Inc. or its affiliates | Invoked as an external binary; not bundled | Not integrated yet |
| Strands Decider | Apache-2.0 for code (LICENSE checked; no NOTICE file); model weights under their own terms, possibly Gemma terms [verify on the model cards] | Not stated in its repository [verify]; weights per model card | Installed and served in a separate environment, called over HTTP; never imported | Not integrated yet |
| MCP Agent Mail | MIT plus a rider that grants no rights to named parties | Its authors | Feature names only, from public documentation, clean-room (section 4). No code, no text. | Clean-room rule in force |

## 2. Clean-room rewrites

An earlier internal KrewKal guard package states that some of its parts were derived from an unnamed third-party "source SDK". Its origin and licence could not be confirmed, so by founder decision (2026-12-21) these parts are designed and written fresh for this repository:

| Part | Earlier location (described, not copied) | New location | Rule |
|---|---|---|---|
| Prompt-injection pattern families | guard scanner | `src/krewkal/guard/patterns.py` | Written from public sources (for example the OWASP LLM and agentic guidance) and our own test cases. Done: design in `docs/contracts/safety-checks.md` (sources in its section 11); the earlier implementation was not opened |
| Base64 and high-entropy detector | guard scanner | `src/krewkal/guard/encoding.py` | Written from the definition of the encoding and standard entropy measures. Done: RFC 4648 and Shannon entropy; the earlier implementation was not opened |
| Audit hash-chain record format | guard audit module | `src/krewkal/recorder/` | New format specified in `docs/contracts/` before code is written. Implemented from `recorder.md` only (ADR 0007); the earlier audit module was not opened |
| HMAC signer | guard signing module | `src/krewkal/recorder/` | Replaced by a new design with no HMAC: a hash chain plus Ed25519-signed checkpoints, specified in `docs/contracts/recorder.md`. Built on the Python standard library and the `cryptography` package (Apache-2.0 or BSD-3-Clause, used as a dependency, not copied). The earlier signing module was not opened |

Rules for these parts:

- The implementer does not open the earlier implementation of these four parts. Its public-facing docs and contracts may be read for requirements only.
- The design for each part is written in `docs/contracts/` first, then implemented from that design.
- The pull request that adds each part states that the rule was followed.
- `tests/test_repo_hygiene.py` fails if an identifier from these four parts (pattern family names, chain entry field names, the signer class) appears anywhere in the repository. The list was taken from the earlier package's public contract document and is stored as hashes.

Other parts of the earlier guard package (for example Unicode category handling, the content-free audit field validator and offline verify) are KrewKal's own code and may be reused, once checked not to depend on the four parts above.

## 3. Third-party material included

Each row is one file or function adapted from a third-party source.

| File in this repo | Source project and path | Source commit | Licence | Changes made |
|---|---|---|---|---|
| `src/krewkal/guard/quoting.py` | Idea only, no code copied: Strands Agents SDK, `strands/injection/_xml.py` (`_untrusted_json_block`): untrusted value as ASCII JSON between tags with `</` escaped | not pinned (idea, not code) | Apache-2.0 | Written fresh for the `<krewkal_post>` and `<krewkal_lesson>` formats in post.md section 5 and mcp-tools.md section 5 |
| `src/krewkal/board/lessons.py` | Idea only, no code copied: Strands Stash lesson layout (fixed sections for facts, workflows, decisions, diagnosis) | not pinned (idea, not code) | Apache-2.0 | Written fresh: KrewKal's own section keys, validation and refusal message (mcp-tools.md section 4) |

## 3b. KrewKal earlier code adapted

From the earlier KrewKal agent (`agent/src/krewkal_agent/`). None of it is from the clean-room parts in section 2; the earlier guard package was not opened.

| File in this repo | Earlier file | Changes made |
|---|---|---|
| `src/krewkal/core/service_install.py` | `service_install.py` | Absolute executable path, umask 077, XML escaping and shell quoting of arguments, injectable user home, runner and `which` for tests, uninstall path, systemd `daemon-reload` |
| `src/krewkal/core/ids.py` (`ulid`) | `util.py` | Typed id prefixes from `common.schema.json`, contract timestamp and duration helpers added |
| `src/krewkal/core/paths.py` (`atomic_write`) | `util.py` | fsync before rename, explicit mode, temp file cleanup on failure |

Everything else in `src/krewkal/core/` and `src/krewkal/board/run*.py` was written for this repository from the contracts.

The policy evaluation and drift modules (`src/krewkal/policy/shell.py`, `targets.py`, `rules.py`, `safe_regex.py`, `drift.py`, `lexical.py`, `acceptance.py`, `diff.py`) were written for this repository from policy.md and ADR 0015. MinHash follows Broder's published method (1997); no code was copied. The `regex` package (Apache-2.0 AND CNRI-Python) is a runtime dependency used for search timeouts, not copied.

The release tooling (`release/install.sh`, `release/stamp-install.sh`, `release/homebrew/krewkal.rb`, `.github/workflows/release.yml`, ADR 0023) was written for this repository. It uses, and does not copy or bundle: hatch-fancy-pypi-readme (MIT, a build-time hook for the PyPI readme), twine (Apache-2.0) and cyclonedx-bom (Apache-2.0) run through `uvx` at pinned versions, the GitHub actions `actions/attest-build-provenance`, `actions/upload-artifact` and `actions/download-artifact` (MIT) and `pypa/gh-action-pypi-publish` (BSD-3-Clause) pinned by commit SHA, and Homebrew's `Language::Python::Virtualenv` formula API (BSD-2-Clause), called by the formula draft.

## 3a. Ideas adopted in the contracts

Ideas, not code. Each will get a row in section 3 if code is adapted when it is implemented.

| Contract | Idea | Source | Licence |
|---|---|---|---|
| `docs/contracts/decision.md` | Outcome names and meanings (Proceed, Deny, Guide, Confirm, Transform), most-restrictive composition, `on_error` deny and proceed | Strands Agents SDK, `strands/interventions/actions.py`, `handler.py`, `registry.py` | Apache-2.0 |
| `src/krewkal/policy/outcomes.py` | The same outcome names and composition order, implemented as KrewKal's own data classes. No Strands code is copied: Transform is declared rather than a callable, and Confirm never accepts a typed "y" | Strands Agents SDK, `strands-py/src/strands/interventions/actions.py` at `e47744c` (read for names only) | Apache-2.0 |
| `docs/contracts/post.md`, `judge.md` | Untrusted content as ASCII JSON between tags with `</` escaped; prompt rule that tagged text is data, not instructions | Strands Agents SDK, `strands/injection/_xml.py` (`_untrusted_json_block`), `strands/vended_interventions/hitl/classifier.py` | Apache-2.0 |
| `docs/contracts/recorder.md` | OpenTelemetry GenAI attribute names | OpenTelemetry semantic conventions, as used in Strands Agents SDK telemetry | Apache-2.0 |
| `docs/contracts/task-file.md` | Code-task and SOP section layout | Strands Agent SOP, `code-task-generator.sop.md`, `spec/agent-sops-specification.md` | Apache-2.0 |
| `docs/contracts/mcp-tools.md` | Fixed lesson sections; MCP initialize wait | Strands Stash | Apache-2.0 |
| `docs/contracts/box.md` | Profile keys, telemetry switches, decision record attributes | Strands Box public docs | Apache-2.0 |
| `docs/contracts/judge.md` | `serve` command and `/v1/systemone` request shape | Strands Decider README | Apache-2.0 |
| `docs/contracts/post.md` | Typed messages, threads, no hidden recipients | Feature names in the product spec only (section 4) | n/a |

## 4. Agent Mail clean-room note

- No Agent Mail source code is read by anyone building this repository. Its checkout is kept out of every implementation workspace.
- Board features follow only the feature names already listed in the product spec (typed messages and threads, no BCC, ack-required posts, file leases and a pre-commit guard, search, replay, a communication graph, thread summaries). They are designed from those names and from public documentation.
- A CI check for copied identifiers and strings is planned (spec section 4.6).
- Counsel reviews the licence rider and this process before launch.

### Research that read Agent Mail source

These internal research documents were written before the clean-room rule took effect and read Agent Mail source. They are not inputs to implementation. Spec text derived from them is rewritten from public documentation only.

| Document (internal planning repo) | What was read | Date |
|---|---|---|
| `plans/spec-2.0/sweep-agentmail.md` | Read-only shallow clones of the Rust repo (HEAD `7152bcf`) and the Python repo (HEAD `564ec94`) | 2026-12-21 |
| `plans/spec-2.0/spec-draft.md` | Drew on the sweep above | 2026-12-21 |

The final spec review read only the Agent Mail LICENSE and one line of its SECURITY.md, to check licence claims.

## 5. Generated content

Code in this repository may be written with AI coding assistants under human direction. The same provenance rules apply to it: an assistant is not given access to material covered by section 2 or section 4.
