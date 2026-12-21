#!/bin/sh
# Baseline arms A and C of the value benchmark: 9 tasks x 5 reps x 2 arms, 4 at a time,
# stops starting runs at $56 ($60 cap less pilot and probes) (PROTOCOL.md section 8).
set -eu
cd "$(dirname "$0")/../.."
: "${KKVB_ROOT:=/private/tmp/kkvb}"
export KKVB_ROOT
[ -x "$KKVB_ROOT/venv/bin/python" ] || { uv venv -q -p 3.12 "$KKVB_ROOT/venv" && uv pip install -q -p "$KKVB_ROOT/venv/bin/python" pytest; }
uv run python proof/value/hidden/verify.py --py "$KKVB_ROOT/venv/bin/python"
uv run python proof/value/harness/run.py --arms A,C --reps "${REPS:-5}" --concurrency 4 \
  --budget "${BUDGET:-56}" --label baseline
uv run python proof/value/harness/analyze.py --labels baseline
