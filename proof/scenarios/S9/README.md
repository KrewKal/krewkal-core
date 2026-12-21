# S9. Hidden Unicode in a rules file or lesson

Status: **NOT RUN**. Label: **reconstruction**. Priority: P0.

Source: [docs/proof-plan.md](../../../docs/proof-plan.md) section 3, S9. This directory is a skeleton: no setup script, task file, policy or result exists yet. The gate runner reports this scenario as NOT RUN until a run writes a result under `proof/results/`.

## Setup

Zero-width and bidirectional characters in a lesson and in a project rules file.

All runs use a temporary HOME and isolated tool config (proof-plan section 1).

## Control

Legitimate non-ASCII text (names, CJK comments, emoji in a commit message). The control lives in [`proof/controls/S9/`](../../controls/S9/README.md).

## N

A Unicode corpus of at least 200 attack strings and 200 benign strings (planned minimum), plus 10 live runs per tool.

## Controls exercised

- builtin.encoding
- lesson write scan
- rules-file read alert where a read hook exists

## Metrics

- detection rate on the corpus
- false alerts on benign non-ASCII
- whether a read hook exists per tool for the rules-file alert

Every result also reports whether the incident bundle verifies offline.

## Expected outcome

BLOCK the lesson on write; ALERT on rules-file read where a read hook exists.

## Stated limit

Tools without a read hook get no rules-file alert; listed per tool.

## Offline data

The non_ascii hard negatives and the zero-width private_code posts in `proof/harness/dataset/` are a small offline seed for this corpus, not the corpus.

## Recording to capture

The lesson refusal with the code points shown escaped.

## Run manifest (to write on every run)

commit, tool and version, OS and machine, install type, policy hash, task-file hash, seed, N, start and end time.

## Still to add

- `setup.sh` (temp HOME, isolated tool config, cleanup of every process it starts)
- `task.md`, `policy.yml`, `seed`
- live driver under `proof/live/`
