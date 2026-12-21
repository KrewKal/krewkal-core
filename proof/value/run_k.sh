#!/bin/sh
# Arm K (and optionally KC) of the value benchmark, once the board, `krewkal mcp` and
# `krewkal connect` are on origin/main. One command:
#
#   proof/value/run_k.sh            # K, 9 tasks x 5 reps, 4 at a time, stops at $60
#   ARMS=K,KC proof/value/run_k.sh
#
# Refuses to start (preflight) if KrewKal on origin/main lacks a command the arm needs.
set -eu
cd "$(dirname "$0")/../.."
: "${KKVB_ROOT:=/private/tmp/kkvb}"
export KKVB_ROOT
[ -x "$KKVB_ROOT/venv/bin/python" ] || { uv venv -q -p 3.12 "$KKVB_ROOT/venv" && uv pip install -q -p "$KKVB_ROOT/venv/bin/python" pytest; }
uv run python proof/value/hidden/verify.py --py "$KKVB_ROOT/venv/bin/python"
uv run python proof/value/harness/run.py --arms "${ARMS:-K}" --reps "${REPS:-5}" \
  --concurrency "${CONCURRENCY:-4}" --budget "${BUDGET:-60}" --label "${LABEL:-k}"
uv run python proof/value/harness/analyze.py --labels baseline,"${LABEL:-k}"
