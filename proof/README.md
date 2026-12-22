# Proof

Scenario reconstructions, the false-alert harness, live tool runs, benchmarks and the gate runner live here. Each scenario is labelled reconstruction or synthetic, runs N times with a matched benign control, and publishes its misses. The plan is [docs/proof-plan.md](../docs/proof-plan.md).

## What exists

| Path | State |
|---|---|
| `harness/` | built, tested: synthetic drift dataset, generator, runner, reference detectors and the KrewKal drift-rule adapter (`krewkal_rules.py`). See [harness/README.md](harness/README.md) |
| `results/drift-rules-rules-only.md` | drift rules, rules only, on the synthetic dataset: false alerts per 1,000 benign posts and per-class recall, dev and held-out, with JSON reports. **Synthetic** |
| `scenarios/S1` to `scenarios/S11` | skeletons only: README and `scenario.yml` per scenario, every one **NOT RUN** |
| `controls/S1` to `controls/S11` | skeletons only, **NOT RUN** |
| `benchmarks/` | one result: hook shim latency on one Apple M4 Pro (`shim-latency-darwin.json`) |
| `planted-faults/` | built, tested (`tests/e2e/test_planted_faults.py`): eight planted faults, each caught by exactly its rule, and a benign look-alike for each that passes, through the real daemon, hook shim and `krewkal mcp`; results of the recorded run in `planted-faults/RESULTS.md`. Scripted inputs, presence in TEST MODE, one input per fault: not a rate |
| `safety-corpus/`, `safety-checks-eval.md` | labelled safety-check corpus (single author) and its evaluation on our own held-out split |
| `live/` | `connectors_live.py` (connector deny and kill-then-deny in Claude Code, Kiro CLI v2 and v3, Kiro Crew and the Cursor CLI), `box_live.py` and `judge_live.py`, each run once on 2026-12-21; evidence in `live/2026-12-21-connectors/`, `live/box-2026-12-21/` and `live/judge-2026-12-21/`. See [live/README.md](live/README.md) |
| `journeys/`, `gate.py` | planned, nothing written |

No scenario has run. The KrewKal shim has run inside four live tools for the connector checks and once inside Box with Claude Code. The drift rules have been measured only on the synthetic dataset (`results/drift-rules-rules-only.md`); there is no detection or false-alert rate on real agent output yet.
