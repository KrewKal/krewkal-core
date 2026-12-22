#!/usr/bin/env bash
# Clip: eight planted faults and their benign look-alikes, through the real daemon, hook
# shim and krewkal mcp servers (proof/planted-faults/run_faults.py). The scenario makes its
# own throwaway HOME under /tmp; presence uses the guarded TEST MODE.
# Usage: planted-faults.sh <venv-bin-dir> <repo-root>
# Recorded with:
#   asciinema rec --headless --window-size 120x40 -i 1.2 \
#     -c "bash videos/library/scripts/planted-faults.sh .venv/bin ." planted-faults.cast
set -u
BIN="$(cd "$1" && pwd)"
ROOT="$(cd "$2" && pwd)"
export PATH="$BIN:/usr/bin:/bin"
export LANG=C TMPDIR=/tmp
cd "$ROOT" || exit 1
printf '\033[2;37m# KrewKal: 8 planted faults, each caught by exactly its rule; a look-alike for each passes.\033[0m\n'
printf '\033[2;37m# Tool calls go through the Claude Code hook shim, posts through krewkal mcp.\033[0m\n\n'
sleep 1.5
# The same run writes proof/planted-faults/RESULTS.md, so its record ids match the clip.
"$BIN/python" proof/planted-faults/run_faults.py --pace "${PACE:-1.6}" --headline \
  --results proof/planted-faults/RESULTS.md
sleep 3
