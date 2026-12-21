# Shared helpers for the recorded clips. Source it from a clip script; it sets up a
# throwaway HOME under /tmp (presence in the guarded TEST MODE, null keyring) and the
# typing helpers. Nothing here touches the real home, keychain or tool settings.
#   kk_world            create the throwaway HOME and workspace, cd into the workspace
#   kk_cleanup          stop the daemon and delete the throwaway HOME
#   note / run / type_cmd   on-screen comment, typed-and-run command, typed command only

kk_world() {
  BASE="$(mktemp -d /tmp/kkclip.XXXXXX)"
  export HOME="$BASE/home"
  export KREWKAL_HOME="$HOME/.krewkal"
  export KREWKAL_TEST_PRESENCE=ok
  export PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring
  export LANG=C TMPDIR=/tmp
  export DISABLE_TELEMETRY=1 DO_NOT_TRACK=1 DISABLE_AUTOUPDATER=1 DISABLE_ERROR_REPORTING=1
  export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
  mkdir -m 700 "$HOME" "$KREWKAL_HOME"
  mkdir "$BASE/ws"
  WS="$(cd "$BASE/ws" && pwd -P)"
  # The presence test-mode marker: lets `krewkal` answer presence checks with no person.
  "${KK_PYTHON:-python3}" -I -c "import sys; from pathlib import Path; from krewkal.core.presence.testmode import write_marker; write_marker(Path(sys.argv[1]), Path(sys.argv[2]))" "$HOME" "$KREWKAL_HOME"
  git init -q "$WS"
  cd "$WS" || exit 1
}

# kk_link_claude <path>: put `claude` in a neutral directory, so on-screen paths do not
# show where it lives on the recording machine.
kk_link_claude() {
  mkdir -p "$BASE/tools"
  ln -s "$1" "$BASE/tools/claude"
}

kk_cleanup() {
  local pid
  pid="$(cat "$KREWKAL_HOME/run/krewkald.pid" 2>/dev/null)"
  [ -n "$pid" ] && kill "$pid" 2>/dev/null
  sleep 1
  rm -rf "$BASE"
}

PS="\033[1;32mdemo\033[0m:\033[1;34mws\033[0m$ "
note() { printf '\033[2;37m# %s\033[0m\n' "$*"; sleep "${NOTE_DELAY:-1.4}"; }
type_cmd() {
  printf "$PS"
  local s="$*" i
  for ((i = 0; i < ${#s}; i++)); do printf '%s' "${s:i:1}"; sleep "${TYPE_DELAY:-0.022}"; done
  printf '\n'; sleep 0.3
}
run() { type_cmd "$*"; eval "$*"; echo; sleep "${RUN_DELAY:-1.4}"; }

# decisions: the run's decision records, one line each (records hold no command text).
decisions() {
  "${KK_PYTHON:-python3}" -I - "$KREWKAL_HOME/recorder/records.jsonl" <<'PY'
import json, sys
for line in open(sys.argv[1]):
    r = json.loads(line)
    if r["type"] != "decision":
        continue
    a = r["attrs"]
    print(f"{a.get('krewkal.tool.normalized', '?'):15} agent={a.get('gen_ai.agent.id', '?'):18} "
          f"{a['krewkal.decision.outcome']:8} rules={','.join(a['krewkal.rule.ids']) or '-'}")
PY
}
