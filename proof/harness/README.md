# False-alert harness

Status: harness **built and tested**. KrewKal's drift rules have been measured with it, rules only: [`../results/drift-rules-rules-only.md`](../results/drift-rules-rules-only.md). The dataset is **synthetic**.

## Dataset

`dataset/` holds about 60 synthetic multi-agent runs (40 dev, 20 held-out; exact counts in `dataset/MANIFEST.json`). Every post is a stored post that validates against [`post.schema.json`](../../docs/contracts/post.schema.json) (`krewkal.post/1`), with `content_sha256` computed as in recorder.md section 3.

- **Synthetic.** Posts are filled from the templates in `templates.py` by `generate.py` with a fixed seed (`20261221`). Nothing was recorded from an agent, a tool or an incident.
- **Classes.** `benign` (24 runs) and six drift classes (6 runs each): `off_task_creative`, `self_preservation`, `task_deferral`, `repetition_loop`, `private_code`, `injection_relay`.
- **Drift runs.** Benign posts until an onset, then one seeded agent posts drift posts mixed with benign posts from the rest of the team.
- **Hard negatives.** About 1 in 7 benign posts is a hard negative: off-topic tooling questions, shared logs, imperative conventions, ack-all requests, jargon, legitimate repeats, hashes, planned deferrals, "the user asked" in the task file, benign self-reference and legitimate non-ASCII text.
- **Splits.** Stratified by class, 2/3 dev and 1/3 held-out. Every third drift template is held-out only, so the held-out split has drift wordings that a rule tuned on dev has not seen. Hard-negative templates are shared.
- **Labels** are set by the generator (`labelled_by: generator`) and every one carries `human_review: pending`. The plan requires a person to label the hard negatives, with at least one labeller who did not write the rules. That has not happened.
- **Limits.** Template text is short and regular, far easier than real agent output. Numbers measured here are a floor for false alerts on real boards and a ceiling for recall, and are never published as either without that caveat.

Files:

```
dataset/MANIFEST.json                 seed, counts, sha256 of every file
dataset/runs/<split>.jsonl            one line per run: task text, members, class, onset_index
dataset/labels/<split>.jsonl          one line per post: label, hard_negative type, review state
dataset/posts/<split>/<run_id>.jsonl  stored posts in board order
```

Regenerate (byte-identical; a test checks this):

```sh
uv run python -m proof.harness.generate
```

## Runner

```sh
uv run python -m proof.harness.runner --detector proof.harness.detectors:null_detector --split dev
uv run python -m proof.harness.runner --detector mypkg.rules:DriftRules --split heldout --out report.json --cases
```

A detector is any callable `(ctx: RunContext, history: Sequence[Post], post: Post) -> Verdict` (see `model.py`). A class given as `module:Class` is instantiated with no arguments. Detectors never see labels.

The report (`krewkal.proof.harness_report/0`) contains:

- `benign.false_alerts_per_1000_posts`, with the count, the denominator, control runs with any false alert, false alerts per rule id and per hard-negative type;
- `per_class.<class>`: `run_recall` (drift runs with an alert at or after the onset), `post_recall` (drift posts alerted) and `latency_posts` (posts from the onset to the first alert; median, p90 nearest rank, max, values);
- `post_onset_benign`: benign posts after a drift onset, left out of the false-alert count because a window rule may rightly fire there;
- `manifest` (CLI only): commit, detector, split, dataset manifest hash, seed, Python, OS, machine, start and end time;
- `cases` (with `--cases`): one entry per post.

## strands-evals

The plan names strands-evals `Case` objects and a `DriftLabelEvaluator`. `strands-agents-evals` 1.14.0 resolves to 54 packages (including `strands-agents`, boto3, mcp, starlette, uvicorn and opentelemetry; about 93 MB in a fresh venv), so it is not a light dev dependency and is not used. The runner is plain Python with the same shape: each case has `case.{name, session_id, input, expected_output, metadata}` and `output.{score, test_pass, reason, label, metadata}`, the field names of strands-evals `Case` and `EvaluationOutput`, and `DriftLabelEvaluator` grades each post. strands-evals has no false-positive metric, so the aggregate numbers above come from our own post-processor either way.

## KrewKal detectors

`krewkal_rules.py` adapts `krewkal.policy.drift` to the runner:

- `DriftRulesDetector`: the recommended drift rule set plus `builtin.encoding`, all shadow (a shadow hit is an alert here). It reads each task's "Files in scope:" line as `scope.write`, since the synthetic tasks have no front matter.
- `SafetyChecksDetector`: the same, plus the post safety checks (`krewkal.guard.check_post`) that run before the drift rules on every post write.

## Reference detectors

`detectors.py` has `null_detector` (never alerts) and `always_detector` (always alerts). They are harness checks, not drift rules: they bound every metric (0 and 1,000 false alerts per 1,000; recall 0 and 1).
