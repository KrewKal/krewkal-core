#!/bin/sh
# Build the macOS presence helper that a release wheel ships (ADR 0032).
#
#   sh release/build-presence-helper.sh OUT_DIR
#
# Run from the repository root on macOS, in the release workflow's `helper` job. It
# compiles src/krewkal/core/presence/macos/krewkal_presence.swift for arm64 and x86_64,
# joins them into one binary, and writes OUT_DIR/krewkal-presence and OUT_DIR/helper.json.
#
# Two modes, chosen by the APPLE_TEAM_ID secret:
#
# - pre-release (APPLE_TEAM_ID empty): the helper gets an ad-hoc signature only. Its
#   SHA-256 goes into helper.json with "mode": "prerelease"; a release build accepts
#   that one helper and no other unsigned helper.
# - signed (APPLE_TEAM_ID set): the helper is signed with the Developer ID Application
#   certificate from APPLE_DEVELOPER_ID_P12_BASE64 / APPLE_DEVELOPER_ID_P12_PASSWORD
#   (hardened runtime, secure timestamp) and notarised with the App Store Connect API key
#   in APPLE_NOTARY_KEY_P8_BASE64 / APPLE_NOTARY_KEY_ID / APPLE_NOTARY_ISSUER_ID.
#   RELEASE_TEAM_ID in macos_auth.py must name the same team.
#
# docs/release.md, "Signed presence helper", says how the founder sets up the secrets.
set -eu

fail() { printf 'build-presence-helper: %s\n' "$*" >&2; exit 1; }

[ "$#" -eq 1 ] || fail "usage: build-presence-helper.sh OUT_DIR"
OUT="$1"
SRC="src/krewkal/core/presence/macos/krewkal_presence.swift"
AUTH="src/krewkal/core/presence/macos_auth.py"
IDENTIFIER="dev.krewkal.presence"
MIN_MACOS="13.0"
[ -f "$SRC" ] || fail "run from the repository root ($SRC not found)"
[ "$(uname -s)" = "Darwin" ] || fail "needs macOS"

# The team id the code trusts: RELEASE_TEAM_ID = "XXXXXXXXXX", or empty when it is None.
CODE_TEAM="$(sed -n 's/^RELEASE_TEAM_ID: str | None = "\([A-Z0-9]\{10\}\)"$/\1/p' "$AUTH")"
grep -q '^RELEASE_TEAM_ID: str | None = ' "$AUTH" || fail "RELEASE_TEAM_ID line not found in $AUTH"

TEAM="${APPLE_TEAM_ID:-}"
if [ -n "$TEAM" ]; then
  MODE="signed"
  case "$TEAM" in
    *[!A-Z0-9]*) fail "APPLE_TEAM_ID is not a 10-character Apple team id" ;;
  esac
  [ "${#TEAM}" -eq 10 ] || fail "APPLE_TEAM_ID is not a 10-character Apple team id"
  [ "$CODE_TEAM" = "$TEAM" ] || fail "RELEASE_TEAM_ID in $AUTH must be \"$TEAM\" for a signed build"
  for name in APPLE_DEVELOPER_ID_P12_BASE64 APPLE_DEVELOPER_ID_P12_PASSWORD \
    APPLE_NOTARY_KEY_P8_BASE64 APPLE_NOTARY_KEY_ID APPLE_NOTARY_ISSUER_ID; do
    eval "value=\${$name:-}"
    [ -n "$value" ] || fail "APPLE_TEAM_ID is set but the $name secret is missing"
  done
else
  MODE="prerelease"
  # A build whose code trusts a team but has no certificate would refuse every helper.
  [ -z "$CODE_TEAM" ] || fail "RELEASE_TEAM_ID is set in $AUTH but the APPLE_TEAM_ID secret is not"
fi

WORK="$(mktemp -d)"
KEYCHAIN=""
cleanup() {
  if [ -n "$KEYCHAIN" ]; then security delete-keychain "$KEYCHAIN" >/dev/null 2>&1 || true; fi
  rm -rf "$WORK"
}
trap cleanup EXIT INT TERM

compile() { # compile ARCH [extra swiftc flags...]
  arch="$1"; shift
  xcrun swiftc "$@" -O -swift-version 5 -target "${arch}-apple-macos${MIN_MACOS}" \
    -framework LocalAuthentication -o "$WORK/helper-$arch" "$SRC" 2> "$WORK/swiftc.err"
}
for arch in arm64 x86_64; do
  compile "$arch" && continue
  # Some Command Line Tools updates leave a stale module.modulemap next to
  # bridging.modulemap and every import fails; hide it with a VFS overlay, as
  # build_helper in macos_auth.py does.
  STALE="$(sed -n 's|^\(/[^ ]*/usr/include/swift/module\.modulemap\):[0-9]*:[0-9]*: error: redefinition of module.*|\1|p' \
    "$WORK/swiftc.err" | head -n 1)"
  [ -n "$STALE" ] || { cat "$WORK/swiftc.err" >&2; fail "swiftc failed for $arch"; }
  : > "$WORK/empty.modulemap"
  printf '{"version": 0, "roots": [{"name": "%s", "type": "file", "external-contents": "%s"}]}\n' \
    "$STALE" "$WORK/empty.modulemap" > "$WORK/overlay.json"
  compile "$arch" -vfsoverlay "$WORK/overlay.json" -Xcc -ivfsoverlay -Xcc "$WORK/overlay.json" \
    || { cat "$WORK/swiftc.err" >&2; fail "swiftc failed for $arch"; }
done
lipo -create -output "$WORK/krewkal-presence" "$WORK/helper-arm64" "$WORK/helper-x86_64"
chmod 0700 "$WORK/krewkal-presence"

if [ "$MODE" = "signed" ]; then
  KEYCHAIN="$WORK/signing.keychain-db"
  KC_PASS="$(openssl rand -hex 24)"
  security create-keychain -p "$KC_PASS" "$KEYCHAIN"
  security set-keychain-settings -lut 3600 "$KEYCHAIN"
  security unlock-keychain -p "$KC_PASS" "$KEYCHAIN"
  printf '%s' "$APPLE_DEVELOPER_ID_P12_BASE64" | base64 --decode > "$WORK/devid.p12"
  security import "$WORK/devid.p12" -k "$KEYCHAIN" -P "$APPLE_DEVELOPER_ID_P12_PASSWORD" \
    -T /usr/bin/codesign >/dev/null
  rm -f "$WORK/devid.p12"
  security set-key-partition-list -S apple-tool:,apple: -s -k "$KC_PASS" "$KEYCHAIN" >/dev/null
  # codesign looks identities up in the search list, so put this keychain on it.
  # shellcheck disable=SC2046
  security list-keychains -d user -s "$KEYCHAIN" $(security list-keychains -d user | tr -d '"')
  IDENTITY="$(security find-identity -v -p codesigning "$KEYCHAIN" \
    | awk -v team="($TEAM)" '/Developer ID Application/ && index($0, team) { print $2; exit }')"
  [ -n "$IDENTITY" ] || fail "no Developer ID Application identity for team $TEAM in the certificate"
  codesign --force --options runtime --timestamp --identifier "$IDENTIFIER" \
    --keychain "$KEYCHAIN" --sign "$IDENTITY" "$WORK/krewkal-presence"

  printf '%s' "$APPLE_NOTARY_KEY_P8_BASE64" | base64 --decode > "$WORK/notary.p8"
  ditto -c -k --keepParent "$WORK/krewkal-presence" "$WORK/krewkal-presence.zip"
  xcrun notarytool submit "$WORK/krewkal-presence.zip" --key "$WORK/notary.p8" \
    --key-id "$APPLE_NOTARY_KEY_ID" --issuer "$APPLE_NOTARY_ISSUER_ID" \
    --wait --timeout 30m --output-format json > "$WORK/notary.json"
  rm -f "$WORK/notary.p8"
  STATUS="$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("status", ""))' \
    < "$WORK/notary.json")"
  [ "$STATUS" = "Accepted" ] || fail "notarisation status: ${STATUS:-unknown}; $(cat "$WORK/notary.json")"
  # A bare Mach-O binary cannot be stapled; Gatekeeper finds the ticket online.
else
  codesign --force --sign - --identifier "$IDENTIFIER" "$WORK/krewkal-presence"
fi

mkdir -p "$OUT"
cp "$WORK/krewkal-presence" "$OUT/krewkal-presence"
chmod 0700 "$OUT/krewkal-presence"
SHA="$(shasum -a 256 "$OUT/krewkal-presence" | cut -d ' ' -f 1)"
SOURCE_SHA="$(shasum -a 256 "$SRC" | cut -d ' ' -f 1)"
printf '{"mode": "%s", "sha256": "%s", "source_sha256": "%s", "team_id": "%s", "identifier": "%s"}\n' \
  "$MODE" "$SHA" "$SOURCE_SHA" "$TEAM" "$IDENTIFIER" > "$OUT/helper.json"
cat "$OUT/helper.json"
