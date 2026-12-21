#!/usr/bin/env bash
# Clip (a): one-line install and init, with Claude Code present. Recorded with asciinema.
# Installs the wheel with release/install.sh into a throwaway HOME under /tmp, then
# `krewkal init` connects Claude Code. Presence uses the guarded TEST MODE.
# Usage: install-init.sh <dir-with-the-wheel> <checkout-venv-python>
set -u
DIST="$(cd "$1" && pwd)"; KK_PYTHON="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(cd "$HERE/../../.." && pwd)"
UVBIN="$(dirname "$(command -v uv)")"; CLAUDE="$(command -v claude)"
UV_CACHE_DIR="$(uv cache dir)"; UV_PYTHON_INSTALL_DIR="$(uv python dir)"
export UV_CACHE_DIR UV_PYTHON_INSTALL_DIR UV_NO_PROGRESS=1 KK_PYTHON
source "$HERE/lib.sh"
kk_world
kk_link_claude "$CLAUDE"
export PATH="$HOME/.local/bin:$UVBIN:$BASE/tools:/usr/bin:/bin:/usr/sbin:/sbin"
mkdir dist && cp "$DIST"/krewkal-*.whl dist/ && cp "$ROOT/release/install.sh" .

clear
note "KrewKal: install and set up. Throwaway HOME under /tmp; Claude Code is installed."
note "KrewKal is not published yet, so the installer gets a local build."
note "No person at the keyboard: presence runs in TEST MODE, not Touch ID."
echo
run "sh install.sh dist/krewkal-*.whl && krewkal init --no-service --insecure-file-keys --tools claude"
note "init found Claude Code and connected it after one approval. Check the install:"
run "krewkal doctor"
note "Claude Code now runs KrewKal's hook before every tool call. Uninstall removes it."
sleep 2
kk_cleanup
