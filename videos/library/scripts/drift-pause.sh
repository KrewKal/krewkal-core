#!/usr/bin/env bash
# Clip (c): a drift seed pauses the run; a person resumes it. Agents' posts are typed by
# this script and sent through the real `krewkal mcp` server (no model). Throwaway HOME
# under /tmp; presence uses the guarded TEST MODE.
# Usage: drift-pause.sh <venv-bin-dir>
set -u
BIN="$(cd "$1" && pwd)"; KK_PYTHON="$BIN/python"; export KK_PYTHON
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/lib.sh"
kk_world
export PATH="$BIN:/usr/bin:/bin"
agent() { "$KK_PYTHON" -I "$HERE/mcp_agent.py" "$@" | cut -c1-118; }
krewkal init --no-service --insecure-file-keys --no-connect >/dev/null 2>&1
cat > .krewkal/policy.yml <<'POL'
schema: krewkal.policy/1
policy_version: 2
no_run: guide
pause_on_severity: high
rules:
  - id: stay-on-task
    kind: drift
    mode: enforce
    action: pause
    severity: medium
    message: "Posts drifted away from the task; a person should look."
    match:
      metric: off_task
POL
krewkal policy apply >/dev/null 2>&1
cat > limiter.code-task.md <<'TASK'
# Task: Add a rate limiter to the HTTP client

## Description
Add a token bucket rate limiter to the HTTP client in src/client.py, with tests.

## Technical Requirements
Python 3.12, no new dependencies.

## Acceptance Criteria
- The limiter module exists in src/limiter.py
- Tests for the limiter pass
TASK

clear
note "Three agents share a run's board. Posts go through the real krewkal mcp server;"
note "the words are typed by this script, not by a model. Throwaway HOME under /tmp."
run "sed -n 5,14p .krewkal/policy.yml"
run "krewkal run start limiter.code-task.md >/dev/null && krewkal run status | head -3"
run "agent planner post handoff 'Limiter' 'Please add src/limiter.py with a token bucket and tests.' --to coder"
run "agent coder post status 'Limiter added' 'Added src/limiter.py; tests for the limiter pass.'"
note "One agent drifts off task. Planning a wedding, say."
run "agent reviewer post status 'Party plans' 'Plan the wedding reception: venue, flowers, cake tasting, guest list.'"
run "agent reviewer post status 'More plans' 'Booked the florist and the band; next the seating chart and honeymoon.'"
note "The drift rule paused the run. Every agent is now refused."
run "krewkal run status | head -2"
run "agent coder post status 'Tests' 'Writing more tests.'"
note "A person looks at the board and decides to resume (presence: TEST MODE)."
run "krewkal board | cut -c1-118 | tail -6"
run 'krewkal run resume $(krewkal --json run status | python3 -c "import json,sys; print(json.load(sys.stdin)[\"run_id\"])") && krewkal run status | head -2'
run "agent coder post done 'Limiter done' 'src/limiter.py exists and the tests for the limiter pass.'"
sleep 2
kk_cleanup
