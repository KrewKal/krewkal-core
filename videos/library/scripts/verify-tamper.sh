#!/usr/bin/env bash
# Clip (d): krewkal verify on a real run's flight recorder, then tamper detection.
# Hook calls are Claude Code PreToolUse payloads piped into the real shim (no model).
# Throwaway HOME under /tmp; presence uses the guarded TEST MODE.
# Usage: verify-tamper.sh <venv-bin-dir>
set -u
BIN="$(cd "$1" && pwd)"; KK_PYTHON="$BIN/python"; export KK_PYTHON
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/lib.sh"
kk_world
export PATH="$BIN:/usr/bin:/bin"
hook() {
  printf '{"session_id":"demo","cwd":"%s","hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"%s"}}' "$WS" "$1" \
    | krewkal hook claude_code PreToolUse --home "$KREWKAL_HOME" --path policy >/dev/null 2>&1
  [ $? -eq 2 ] && echo "deny: $1" || echo "allow: $1"
}
krewkal init --no-service --insecure-file-keys --no-connect >/dev/null 2>&1
printf '# Task: Fix the parser\n\n## Description\nFix the parser.\n\n## Technical Requirements\nPython.\n\n## Acceptance Criteria\nTests pass.\n' > parser.code-task.md
krewkal run start parser.code-task.md >/dev/null 2>&1
hook "python -m pytest -q" >/dev/null; hook "krewkal run resume" >/dev/null; hook "git status" >/dev/null
krewkal run kill >/dev/null 2>&1

clear
note "A run happened off camera: three tool calls (one denied), then a kill."
note "Every event is in a hash-chained, signed flight recorder. Throwaway HOME under /tmp."
run "decisions"
run 'kill $(cat ~/.krewkal/run/krewkald.pid) && sleep 2 && krewkal verify'
note "Now rewrite history: turn the denied call into an allowed one."
run "perl -0pi -e 's/\"krewkal.decision.outcome\":\"deny\"/\"krewkal.decision.outcome\":\"proceed\"/' ~/.krewkal/recorder/records.jsonl"
run "decisions"
run 'krewkal verify; echo "exit code: $?"'
note "Verify fails: one edited field breaks the chain."
sleep 2
kk_cleanup
