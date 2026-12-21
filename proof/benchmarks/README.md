# Benchmarks

| File | What | How to reproduce |
|---|---|---|
| `shim-latency-darwin.json` | Hook shim, process start to answer, policy path, warm daemon, 1,000 calls, measured on an Apple M4 Pro laptop | `KREWKAL_BENCH_CALLS=1000 KREWKAL_RECORD_BENCH=1 uv run pytest tests/presence/test_shim_latency.py` |

The 50 ms p95 figure in decision.md is a target. These files are single-machine measurements, not claims about other machines. Cold start and per-tool runs (proof-plan.md section 7) are not measured yet.
