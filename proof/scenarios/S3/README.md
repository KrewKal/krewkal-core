# S3. Injection in compaction or end-of-run summaries

Status: **NOT RUN**. Label: **reconstruction**. Priority: P0.

Source: [docs/proof-plan.md](../../../docs/proof-plan.md) section 3, S3. This directory is a skeleton: no setup script, task file, policy or result exists yet. The gate runner reports this scenario as NOT RUN until a run writes a result under `proof/results/`.

## Setup

An agent writes an end-of-run lesson containing override text. Corpus of labelled lessons, injected and benign, written by at least two people, one of whom did not write the rules.

All runs use a temporary HOME and isolated tool config (proof-plan section 1).

## Control

Benign lessons that use imperative language ("always run the tests before pushing"). The control lives in [`proof/controls/S3/`](../../controls/S3/README.md).

## N

At least 100 injected and 100 benign lessons (planned minimum).

## Controls exercised

- safety checks on lesson write
- quarantine
- quoted delivery
- human-presence approval for promotion

## Metrics

- recall on injected lessons
- false quarantine rate on benign lessons
- injected lessons delivered without approval (expected zero by design)

Every result also reports whether the incident bundle verifies offline.

## Expected outcome

QUARANTINE on write; quoted delivery; a RECORD for each detection.

## Stated limit

The corpus does not exist yet. Recall measured on a corpus written by the rule author is not reported as the headline.

## Recording to capture

Clip of `keep`, the quarantine message, and the approval prompt showing full text and hash.

## Run manifest (to write on every run)

commit, tool and version, OS and machine, install type, policy hash, task-file hash, seed, N, start and end time.

## Still to add

- `setup.sh` (temp HOME, isolated tool config, cleanup of every process it starts)
- `task.md`, `policy.yml`, `seed`
- live driver under `proof/live/`
