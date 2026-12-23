#!/bin/sh
# Arm K of the value benchmark, once the board, `krewkal mcp` and `krewkal connect claude_code`
# are on origin/main. Follows the pre-K amendment (PROTOCOL.md section 11):
#
#   1. SMOKE=1 proof/value/run_k.sh      # uncounted plumbing smoke test: W1T1 and W2T1 with K
#                                        # (label k-smoke); look only at delivery records
#   2. proof/value/harness/k_freeze.py   # pin the commit, save what K injects, grep must be empty
#   3. BUDGET=<founder's K cap> proof/value/run_k.sh
#                                        # counted: rep blocks holding A, C, S, N and K together
#
# Refuses to start (preflight) if KrewKal on origin/main lacks a command the arm needs, and the
# counted step refuses to start without a freeze or without a founder-set BUDGET.
set -eu
cd "$(dirname "$0")/../.."
: "${KKVB_ROOT:=/private/tmp/kkvb}"
export KKVB_ROOT
[ -x "$KKVB_ROOT/venv/bin/python" ] || { uv venv -q -p 3.12 "$KKVB_ROOT/venv" && uv pip install -q -p "$KKVB_ROOT/venv/bin/python" pytest; }
uv run python proof/value/hidden/verify.py --py "$KKVB_ROOT/venv/bin/python" > "$KKVB_ROOT/verify.log"
tail -1 "$KKVB_ROOT/verify.log"
if [ "${SMOKE:-0}" = 1 ]; then
  exec uv run python proof/value/harness/run.py --arms K --tasks W1T1,W2T1 --reps 1 \
    --concurrency 2 --budget "${BUDGET:-5}" --label "${SMOKE_LABEL:-k-smoke}"
fi
FREEZE="proof/value/results/${LABEL:-k}/freeze/kk-commit.txt"
[ -f "$FREEZE" ] || { echo "no freeze: run the smoke test and k_freeze.py first"; exit 2; }
[ -n "${BUDGET:-}" ] || { echo "set BUDGET to the founder's K cap"; exit 2; }
cmp -s "$FREEZE" "$KKVB_ROOT/kk-commit.txt" || { echo "KrewKal build differs from the freeze"; exit 2; }
rc=0
KKVB_KREWKAL="$KKVB_ROOT/kk-venv/bin/krewkal" uv run python proof/value/harness/run.py \
  --arms "${ARMS:-A,C,S,N,K}" ${TASKS:+--tasks "$TASKS"} --reps "${REPS:-3}" --concurrency "${CONCURRENCY:-2}" \
  --budget "$BUDGET" --label "${LABEL:-k}" || rc=$?
uv run python proof/value/harness/analyze.py --labels baseline,"${LABEL:-k}" > /dev/null
exit "$rc"
