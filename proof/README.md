# Proof

Scenario reconstructions, the false-alert harness, live tool runs, benchmarks and the gate runner live here. Each scenario is labelled reconstruction or synthetic, runs N times with a matched benign control, and publishes its misses. The plan is [docs/proof-plan.md](../docs/proof-plan.md).

## What exists

| Path | State |
|---|---|
| `harness/` | built, tested: synthetic drift dataset, generator, runner, reference detectors. See [harness/README.md](harness/README.md) |
| `scenarios/S1` to `scenarios/S11` | skeletons only: README and `scenario.yml` per scenario, every one **NOT RUN** |
| `controls/S1` to `controls/S11` | skeletons only, **NOT RUN** |
| `benchmarks/` | one result: hook shim latency on one Apple M4 Pro (`shim-latency-darwin.json`) |
| `safety-corpus/`, `safety-checks-eval.md` | labelled safety-check corpus (single author) and its evaluation on our own held-out split |
| `live/` | `box_live.py` and `judge_live.py`, run once each on 2026-12-21; evidence in `live/box-2026-12-21/` and `live/judge-2026-12-21/`. See [live/README.md](live/README.md) |
| `journeys/`, `gate.py`, `results/` | planned, nothing written |

No scenario has run. The KrewKal shim has run live inside one agent tool, once: Claude Code inside Box (`live/box-2026-12-21/`). No detection rate or false-alert rate for any KrewKal drift rule exists yet; the drift rules are built in phase 2 and measured with `harness/` in phase 5.
