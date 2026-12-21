"""Environment variables a judge must never take settings from (docs/contracts/judge.md 3).

Agents can set environment variables, so they must not be able to redirect a judge or supply
its key. The judge code never reads the environment; this module only finds variables that
look like an attempt, so the daemon can log them and raise an alert.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

REFUSED = re.compile(r"^KREWKAL_(JUDGE_\w+|\w+_API_KEY|\w+_BASE_URL|\w+_MODEL)$")
VENDOR = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "AWS_ENDPOINT_URL",
        "AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
    }
)


def refused_variables(environ: Mapping[str, str]) -> list[str]:
    """Names of ``KREWKAL_*`` judge-setting variables present (values are never returned)."""
    return sorted(name for name in environ if REFUSED.match(name))


def ignored_vendor_variables(environ: Mapping[str, str]) -> list[str]:
    """Vendor variables present that KrewKal ignores for judges (no alert: common to have)."""
    return sorted(name for name in environ if name in VENDOR)
