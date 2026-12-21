#!/bin/sh
# Baseline arms of the value benchmark (no KrewKal): A and C on all 9 tasks, S on W2 and W3, N on
# W1 (pre-K amendment, PROTOCOL.md section 11). 5 reps, resumes after a stop.
#
# Budget: the whole value benchmark outside arm K is capped at $150 (founder, 2026-12-21).
# $4.26 was spent outside the runner (model probes, pilot, a stopped run, the arm S probe), so
# the runner gets $145.70. It counts valid runs and runs excluded for infrastructure reasons.
#
# Stops on its own, and stops Claude Code, when Bedrock reports the daily token quota
# ("Too many tokens per day"); the runs it cut are logged in excluded.jsonl and rerun on resume.
set -eu
cd "$(dirname "$0")/../.."
: "${KKVB_ROOT:=/private/tmp/kkvb}"
export KKVB_ROOT
[ -x "$KKVB_ROOT/venv/bin/python" ] || { uv venv -q -p 3.12 "$KKVB_ROOT/venv" && uv pip install -q -p "$KKVB_ROOT/venv/bin/python" pytest; }
uv run python proof/value/hidden/verify.py --py "$KKVB_ROOT/venv/bin/python" > "$KKVB_ROOT/verify.log"
tail -1 "$KKVB_ROOT/verify.log"
rc=0
uv run python proof/value/harness/run.py --arms "${ARMS:-A,C,S,N}" --reps "${REPS:-5}" \
  --concurrency "${CONCURRENCY:-2}" --budget "${BUDGET:-145.7}" --label baseline || rc=$?
uv run python proof/value/harness/analyze.py --labels baseline > /dev/null
exit "$rc"
