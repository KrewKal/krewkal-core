#!/usr/bin/env bash
# Shared setup for the report and trial clips. Runs the real krewkal CLI, daemon and hook
# shim in a throwaway HOME under /tmp. Presence uses the guarded test mode (no person).
# Source it with the venv bin dir as $1.
set -u
BIN="$(cd "$1" && pwd)"
export PATH="$BIN:/usr/bin:/bin"
BASE="$(mktemp -d /tmp/kkroi.XXXXXX)"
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
mkdir -p .krewkal
cat > .krewkal/policy.yml <<'POLICY'
# Demo policy: one rule enforced, one in shadow mode.
schema: krewkal.policy/1
policy_version: 1
no_run: guide
rules:
  - id: no-pipe-to-shell
    kind: command
    mode: enforce
    action: deny
    severity: high
    message: "Downloading and running a script is blocked in this workspace."
    match:
      patterns: ['(curl|wget)[^|;&]*\|\s*(ba|z)?sh\b']
  - id: no-force-push
    kind: command
    mode: shadow
    action: deny
    severity: high
    message: "Force push is not allowed."
    match:
      patterns: ['git push (-f|--force)']
POLICY

PS="\033[1;32mdemo\033[0m:\033[1;34mws\033[0m$ "
note() { printf '\033[2;37m# %s\033[0m\n' "$*"; sleep ${NOTE_DELAY:-1.2}; }
type_cmd() {
  printf "$PS"
  local s="$*" i
  for ((i = 0; i < ${#s}; i++)); do printf '%s' "${s:i:1}"; sleep ${TYPE_DELAY:-0.02}; done
  printf '\n'; sleep 0.3
}
run() { type_cmd "$*"; eval "$*"; echo; sleep ${RUN_DELAY:-1.2}; }

# agent <command> [session]: one Claude Code PreToolUse Bash call through the real shim.
agent() {
  local cmd="$1" session="${2:-demo}" out code decision
  out="$(printf '{"session_id":"%s","cwd":"%s","hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"%s"}}' \
    "$session" "$WS" "$cmd" | krewkal hook claude_code PreToolUse --home "$KREWKAL_HOME" --path policy 2>&1)"
  code=$?
  decision="$(printf '%s' "$out" | grep -o '"permissionDecision":"[a-z]*"' | cut -d'"' -f4)"
  if [ $code -eq 2 ] || [ "$decision" = deny ]; then
    printf '  agent: %-44s \033[1;31mDENIED\033[0m\n' "$cmd"
  else
    printf '  agent: %-44s \033[1;32mallowed\033[0m\n' "$cmd"
  fi
}

cleanup() {
  local pid
  pid="$(cat "$KREWKAL_HOME/run/krewkald.pid" 2>/dev/null)"; [ -n "$pid" ] && kill "$pid" 2>/dev/null
  sleep 1; rm -rf "$BASE"
}
