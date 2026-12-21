#!/bin/sh
# KrewKal installer.
#
#   sh install.sh [SOURCE]
#
# Installs KrewKal into its own virtual environment with `uv tool install` and puts the
# `krewkal` and `krewkald` commands in uv's tool bin directory (usually ~/.local/bin).
# SOURCE is a wheel file, a directory, or any requirement uv understands. Without one it
# uses $KREWKAL_SOURCE, else the KrewKal git repository.
#
# The script changes nothing else: it does not edit shell profiles, agent tool settings
# or anything in ~/.krewkal. `krewkal init` does the setup, after a presence check.
# It needs uv (https://docs.astral.sh/uv/) and downloads Python 3.12 through uv if
# that is missing. It sends no telemetry.
set -eu

DEFAULT_SOURCE="git+https://github.com/KrewKal/krewkal-core"
SOURCE="${1:-${KREWKAL_SOURCE:-$DEFAULT_SOURCE}}"

say() { printf '%s\n' "$*"; }
fail() { printf 'krewkal install: %s\n' "$*" >&2; exit 1; }

command -v uv >/dev/null 2>&1 || fail "uv is needed: https://docs.astral.sh/uv/getting-started/installation/"

case "$(uname -s)" in
  Darwin|Linux) ;;
  *) fail "KrewKal runs on macOS and Linux only" ;;
esac

say "Installing KrewKal into its own environment (uv tool install)"
uv tool install --quiet --force --python 3.12 "$SOURCE" || fail "uv tool install failed"

BIN="$(uv tool dir --bin 2>/dev/null || true)"
if [ -n "$BIN" ] && [ -x "$BIN/krewkal" ]; then
  say "Installed: $BIN/krewkal"
  case ":$PATH:" in
    *":$BIN:"*) ;;
    *) say "Add $BIN to your PATH to run krewkal by name." ;;
  esac
fi
say "Next: krewkal init   (connects the agent tools it finds, after one approval)"
