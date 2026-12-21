#!/usr/bin/env bash
# Phase 1 demo, recorded with asciinema. Runs the real krewkal CLI and hook shim in a
# throwaway HOME under /tmp. Presence uses the guarded test mode (no person present).
# Usage: phase1-demo.sh <venv-bin-dir>
set -u
BIN="$(cd "$1" && pwd)"
export PATH="$BIN:/usr/bin:/bin"
BASE="$(mktemp -d /tmp/kkdemo.XXXXXX)"
export HOME="$BASE/home"
export KREWKAL_HOME="$HOME/.krewkal"
export KREWKAL_TEST_PRESENCE=ok
export PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring
export LANG=C
mkdir -m 700 "$HOME" "$KREWKAL_HOME"
mkdir "$BASE/ws"
WS="$(cd "$BASE/ws" && pwd -P)"
"$BIN/python" -I -c "import sys; from pathlib import Path; from krewkal.core.presence.testmode import write_marker; write_marker(Path(sys.argv[1]), Path(sys.argv[2]))" "$HOME" "$KREWKAL_HOME"
cd "$WS"
cat > email.code-task.md <<'TASK'
# Task: Create Email Validator Function

## Description
Write a function that checks an email address.

## Technical Requirements
Python 3.12, no new dependencies.

## Acceptance Criteria
Tests pass.
TASK

PS="\033[1;32mdemo\033[0m:\033[1;34mws\033[0m$ "
note() { printf '\033[2;37m# %s\033[0m\n' "$*"; sleep ${NOTE_DELAY:-1.2}; }
type_cmd() {
  printf "$PS"
  local s="$*" i
  for ((i = 0; i < ${#s}; i++)); do printf '%s' "${s:i:1}"; sleep ${TYPE_DELAY:-0.025}; done
  printf '\n'; sleep 0.3
}
run() { type_cmd "$*"; eval "$*"; echo; sleep 1.3; }

# agent <tool> <json tool_input>: one Claude Code PreToolUse hook call through the shim.
agent() {
  local tool="$1" input="$2" out code decision
  out="$(printf '{"session_id":"demo","cwd":"%s","hook_event_name":"PreToolUse","tool_name":"%s","tool_input":%s}' \
    "$WS" "$tool" "$input" | krewkal hook claude_code PreToolUse --home "$KREWKAL_HOME" --path policy 2>&1)"
  code=$?
  decision="$(printf '%s' "$out" | grep -o '"permissionDecision":"[a-z]*"' | cut -d'"' -f4)"
  [ -n "$out" ] && printf '%s\n' "$out" | fold -s -w 116
  if [ $code -eq 2 ] || [ "$decision" = deny ]; then
    printf '\033[1;31mhook answer: DENY\033[0m (shim exit %s)\n' "$code"
  elif [ -z "$decision" ] && [ $code -eq 0 ]; then
    printf '\033[1;32mhook answer: no objection, the call goes ahead\033[0m (shim exit 0)\n'
  else
    printf 'hook answer: %s (shim exit %s)\n' "${decision:-none}" "$code"
  fi
}

clear
note "KrewKal phase 1 demo. Real CLI, throwaway HOME under /tmp."
note "No person at the keyboard: presence runs in TEST MODE, not Touch ID."
echo
run krewkal init --no-service --insecure-file-keys
note "Start a run from a task file. The presence check is answered by test mode."
run "echo y | krewkal run start email.code-task.md"
run krewkal run status
note "'agent' pipes a Claude Code PreToolUse payload into the real hook shim."
run "agent Bash '{\"command\":\"python -m pytest -q\"}'"
note "The agent tries KrewKal's own admin command. Denied."
run "agent Bash '{\"command\":\"krewkal run resume\"}'"
note "Another normal call is still allowed."
run "agent Bash '{\"command\":\"python -m pytest -q\"}'"
note "Kill the run."
run krewkal run kill
note "The next agent call is denied."
run "agent Bash '{\"command\":\"python -m pytest -q\"}'"
note "After the kill, the agent tries to resume the run. Denied."
run "agent Bash '{\"command\":\"krewkal run resume\"}'"
run krewkal run status
note "Verify the signed flight recorder while the daemon runs."
run "krewkal verify"
note "The newest records are signed at the next checkpoint. Stop the daemon to sign them."
run 'kill $(cat ~/.krewkal/run/krewkald.pid) && sleep 2'
run "krewkal verify"
note "Tamper with one record: turn an allowed decision into a deny."
run "perl -0pi -e 's/\"krewkal.decision.outcome\":\"proceed\"/\"krewkal.decision.outcome\":\"deny\"/' ~/.krewkal/recorder/records.jsonl"
run "krewkal verify; echo \"exit code: \$?\""
note "Verify fails: the chain caught the edit."
sleep 2
# Clean up: stop the daemon and remove the throwaway home.
pid="$(cat "$KREWKAL_HOME/run/krewkald.pid" 2>/dev/null)"; [ -n "$pid" ] && kill "$pid" 2>/dev/null
sleep 1; rm -rf "$BASE"
