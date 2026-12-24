#!/bin/sh
# KrewKal installer.
#
#   sh install.sh [SOURCE]
#
# Installs KrewKal into its own virtual environment with `uv tool install` and puts the
# `krewkal` and `krewkald` commands in uv's tool bin directory (usually ~/.local/bin).
#
# Where it installs from, first match wins:
#   1. SOURCE, else $KREWKAL_SOURCE: a wheel or sdist file, an https URL of one, a
#      directory, or any requirement uv understands. A file or URL is checked against
#      $KREWKAL_SHA256 when that is set; a URL is refused without it.
#   2. A release copy of this script (RELEASE_VERSION below is filled in by the release
#      workflow): the release wheel from PyPI, checked against RELEASE_WHEEL_SHA256.
#      If PyPI does not have it yet, the git tag of that release.
#   3. The KrewKal git repository (main).
#
# A checksum mismatch always stops the install; it never falls back to another source.
# The script changes nothing else: it does not edit shell profiles, agent tool settings
# or anything in ~/.krewkal. `krewkal init` does the setup, after a presence check.
# It needs uv (https://docs.astral.sh/uv/) and downloads Python 3.12 through uv if
# that is missing. It sends no telemetry.
set -eu

# Filled in by release/stamp-install.sh for a release copy; empty on main.
RELEASE_VERSION=""
RELEASE_WHEEL_SHA256=""

REPO_URL="https://github.com/KrewKal/krewkal-core"
PYPI_FILES="${KREWKAL_PYPI_FILES:-https://files.pythonhosted.org/packages/py3/k/krewkal}"

say() { printf '%s\n' "$*"; }
fail() { printf 'krewkal install: %s\n' "$*" >&2; exit 1; }

command -v uv >/dev/null 2>&1 || fail "uv is needed: https://docs.astral.sh/uv/getting-started/installation/"

case "$(uname -s)" in
  Darwin|Linux) ;;
  *) fail "KrewKal runs on macOS and Linux only" ;;
esac

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | cut -d ' ' -f 1
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | cut -d ' ' -f 1
  else
    fail "need sha256sum or shasum to check the download"
  fi
}

# verify FILE EXPECTED: stop unless FILE has the SHA-256 EXPECTED.
verify() {
  want="$(printf '%s' "$2" | tr 'A-F' 'a-f')"
  case "$want" in
    "" | *[!0-9a-f]*) fail "not a SHA-256 checksum: '$2'" ;;
  esac
  [ "${#want}" -eq 64 ] || fail "not a SHA-256 checksum: '$2'"
  got="$(sha256_of "$1")"
  [ "$got" = "$want" ] || fail "checksum mismatch for $(basename "$1"): expected $want, got $got"
  say "Checksum OK: $(basename "$1") sha256 $got"
}

TMP=""
cleanup() { if [ -n "$TMP" ]; then rm -rf "$TMP"; fi; }
trap cleanup EXIT
trap 'exit 130' INT TERM

# download URL: fetch URL into the temp directory, leaving its path in FILE.
download() {
  if [ -z "$TMP" ]; then
    TMP="$(mktemp -d "${TMPDIR:-/tmp}/krewkal-install.XXXXXX")"
  fi
  name="$(basename "${1%%\?*}")"
  case "$name" in
    *.whl | *.tar.gz) ;;
    *) fail "a URL source must end in .whl or .tar.gz: $1" ;;
  esac
  command -v curl >/dev/null 2>&1 || fail "curl is needed to download $1"
  FILE="$TMP/$name"
  curl -fsSL --proto '=https' --tlsv1.2 -o "$FILE" "$1"
}

install_from() {
  say "Installing KrewKal from $1 into its own environment (uv tool install)"
  uv tool install --quiet --force --python 3.12 "$1" || fail "uv tool install failed"
}

SOURCE="${1:-${KREWKAL_SOURCE:-}}"
EXPECTED="${KREWKAL_SHA256:-}"
FILE=""

if [ -n "$SOURCE" ]; then
  case "$SOURCE" in
    https://*)
      [ -n "$EXPECTED" ] || fail "set KREWKAL_SHA256 to the published checksum to install from a URL"
      download "$SOURCE" || fail "download failed: $SOURCE"
      verify "$FILE" "$EXPECTED"
      install_from "$FILE"
      ;;
    http://*) fail "refusing a plain http source: $SOURCE" ;;
    *)
      if [ -n "$EXPECTED" ]; then
        [ -f "$SOURCE" ] || fail "KREWKAL_SHA256 is set but $SOURCE is not a file"
        verify "$SOURCE" "$EXPECTED"
      fi
      install_from "$SOURCE"
      ;;
  esac
elif [ -n "$RELEASE_VERSION" ]; then
  WHEEL="krewkal-$RELEASE_VERSION-py3-none-any.whl"
  if download "$PYPI_FILES/$WHEEL"; then
    verify "$FILE" "$RELEASE_WHEEL_SHA256"
    install_from "$FILE"
  else
    say "KrewKal $RELEASE_VERSION is not on PyPI yet; installing the v$RELEASE_VERSION git tag"
    install_from "git+$REPO_URL@v$RELEASE_VERSION"
  fi
else
  install_from "git+$REPO_URL"
fi

BIN="$(uv tool dir --bin 2>/dev/null || true)"
if [ -n "$BIN" ] && [ -x "$BIN/krewkal" ]; then
  say "Installed: $BIN/krewkal"
  case ":$PATH:" in
    *":$BIN:"*) ;;
    *) say "Add $BIN to your PATH to run krewkal by name." ;;
  esac
fi
say ""
say "Next steps:"
say "  krewkal lookback  read-only: what your agents did in the last 14 days"
say "  krewkal init      connects the agent tools it finds, after one approval"
say "  krewkal doctor    shows what is guarded, advisory or not connected"
say "  krewkal --help    lists every command"
say "To remove it: krewkal uninstall, then uv tool uninstall krewkal"
