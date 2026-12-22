#!/bin/sh
# Write a release copy of install.sh with the release version and wheel checksum filled in.
#
#   sh release/stamp-install.sh VERSION WHEEL_SHA256 OUT
#
# The release workflow runs this; the copy it writes is attached to the GitHub release
# and listed in SHA256SUMS. It refuses anything that is not a plain version or a
# 64-character hex checksum, so nothing else can be written into the script.
set -eu

fail() { printf 'stamp-install: %s\n' "$*" >&2; exit 1; }

[ "$#" -eq 3 ] || fail "usage: stamp-install.sh VERSION WHEEL_SHA256 OUT"
VERSION="$1"
SHA="$2"
OUT="$3"

case "$VERSION" in
  "" | *[!0-9A-Za-z.+-]*) fail "not a version: '$VERSION'" ;;
esac
case "$SHA" in
  "" | *[!0-9a-f]*) fail "not a lowercase SHA-256 checksum: '$SHA'" ;;
esac
[ "${#SHA}" -eq 64 ] || fail "not a lowercase SHA-256 checksum: '$SHA'"

SRC="$(dirname "$0")/install.sh"
[ "$(grep -c '^RELEASE_VERSION=""$' "$SRC")" -eq 1 ] || fail "RELEASE_VERSION line not found once in $SRC"
[ "$(grep -c '^RELEASE_WHEEL_SHA256=""$' "$SRC")" -eq 1 ] || fail "RELEASE_WHEEL_SHA256 line not found once in $SRC"

sed -e "s/^RELEASE_VERSION=\"\"\$/RELEASE_VERSION=\"$VERSION\"/" \
    -e "s/^RELEASE_WHEEL_SHA256=\"\"\$/RELEASE_WHEEL_SHA256=\"$SHA\"/" \
    "$SRC" > "$OUT"
printf 'stamped %s for %s\n' "$OUT" "$VERSION"
