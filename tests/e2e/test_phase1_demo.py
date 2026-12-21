"""Phase 1 demo, end to end, from the source checkout (see :mod:`tests.e2e.journey`).

The CLI, the daemon and the hook shim run as separate processes from this checkout's
environment, in a temporary HOME. Nothing is mocked: presence uses the guarded test mode
(:mod:`krewkal.core.presence.testmode`), keys use the 0600 file fallback.
"""

from __future__ import annotations

import json
import sys

from tests.e2e.journey import Journey, run_phase1_journey, temp_world


def test_phase1_demo() -> None:
    with temp_world() as world:
        journey = Journey(world, krewkal=[sys.executable, "-m", "krewkal"], python=sys.executable)
        measured = run_phase1_journey(journey)
    print(json.dumps(measured, sort_keys=True))
