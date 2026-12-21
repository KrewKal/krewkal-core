# Proof

Scenario reconstructions, the false-alert harness, live tool runs, benchmarks and the gate runner live here. Each scenario is labelled reconstruction or synthetic, runs N times with a matched benign control, and publishes its misses. The plan is [docs/proof-plan.md](../docs/proof-plan.md).

## What exists

| Path | State |
|---|---|
| `harness/` | built, tested: synthetic drift dataset, generator, runner, reference detectors. See [harness/README.md](harness/README.md) |
| `scenarios/S1` to `scenarios/S11` | skeletons only: README and `scenario.yml` per scenario, every one **NOT RUN** |
| `controls/S1` to `controls/S11` | skeletons only, **NOT RUN** |
| `benchmarks/` | one result: hook shim latency on one Apple M4 Pro (`shim-latency-darwin.json`) |
| `value/` | value benchmark 2 (shared memory for agent teams): synthetic repo, nine tickets, hidden tests, runner and analysis. Protocol pre-registered. Baseline (no memory, static file) stopped at N = 1 per cell by a model quota; KrewKal arm not run. See [value/README.md](value/README.md) |
| `safety-corpus/`, `safety-checks-eval.md` | labelled safety-check corpus (single author) and its evaluation on our own held-out split |
| `live/`, `journeys/`, `gate.py`, `results/` | planned, nothing written |

No scenario or live run of the KrewKal shim inside an agent tool has run. No detection rate or false-alert rate for any KrewKal drift rule exists yet; the drift rules are built in phase 2 and measured with `harness/` in phase 5.
