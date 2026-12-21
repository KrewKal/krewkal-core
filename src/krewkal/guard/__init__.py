"""Safety checks for posts, lessons and task files, written clean-room for this repository.

Design: docs/contracts/safety-checks.md. Modules:

- ``views``: normalised views of a text with offset maps back to it.
- ``charsets``: hidden, bidi, tag and look-alike character classes.
- ``patterns``: injection-pattern families.
- ``encoding``: encoded and high-entropy runs, decoded for re-scanning.
- ``unicode_checks``: invisible, bidi, smuggled and mixed-script characters.
- ``secret_scan``: credential detectors and redaction.
- ``result``: verdicts and the post ``scan`` object.
- ``checks``: runs everything and maps findings to a verdict.
- ``quoting``: quoted, attributed delivery format.
"""

from krewkal.guard.checks import (
    RULES_SHA256,
    check_fields,
    check_post,
    check_text,
    recheck_for_delivery,
)
from krewkal.guard.result import Channel, CheckedPost, Finding, ScanResult, Verdict

__all__ = [
    "RULES_SHA256",
    "Channel",
    "CheckedPost",
    "Finding",
    "ScanResult",
    "Verdict",
    "check_fields",
    "check_post",
    "check_text",
    "recheck_for_delivery",
]
