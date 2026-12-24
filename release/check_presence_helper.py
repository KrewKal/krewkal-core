"""Check a helper built by build-presence-helper.sh with the package's own rules (ADR 0032).

    uv run python release/check_presence_helper.py OUT_DIR

Runs on macOS in the release workflow's `helper` job. It builds the same provider a
release daemon builds and asks whether it would accept the helper: in pre-release mode
the pinned hash must match, in signed mode the Developer ID team must match
``RELEASE_TEAM_ID``. A helper that the released code would refuse fails the release here.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from krewkal.core.presence import macos_auth


def main(argv: list[str]) -> int:
    """Exit 0 when a release build would accept the helper in OUT_DIR."""
    if len(argv) != 1:
        print("usage: check_presence_helper.py OUT_DIR", file=sys.stderr)
        return 2
    out = Path(argv[0])
    helper = out / macos_auth.HELPER_NAME
    manifest = out / macos_auth.MANIFEST_NAME
    mode = json.loads(manifest.read_text(encoding="utf-8"))["mode"]
    provider = macos_auth.MacOSProvider(
        helper=helper,
        dev_build=False,
        require_gui=False,
        team_id=macos_auth.RELEASE_TEAM_ID,
        prerelease_sha256=macos_auth.prerelease_pin(manifest),
    )
    provider.pin()
    problems = []
    if provider.trust_mode != mode:
        problems.append(f"manifest says {mode!r}, the code would run as {provider.trust_mode!r}")
    reason = provider.unavailable_reason(None)
    if reason is not None:
        problems.append(reason)
    if mode == "prerelease":
        sig = macos_auth.signature_state(helper, team_id=None)
        if not sig.valid:
            problems.append(f"ad-hoc signature invalid: {sig.detail}")
    if problems:
        for problem in problems:
            print(f"check_presence_helper: {problem}", file=sys.stderr)
        return 1
    print(f"presence helper accepted: {provider.trust_note()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
