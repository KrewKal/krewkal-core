"""Secret scanner and redaction.

Each detector matches a credential format that its issuer documents
publicly (safety-checks.md section 6 lists the source for each). A detected
secret is replaced by ``[redacted:<type>]`` before the text is stored
(post.md section 3 step 5). The scanner reads the ``plain`` view, so a key
split by zero-width characters or typed in full-width letters is still found,
and the redaction covers the original characters, hidden ones included.

The scanner is a pattern matcher. Credentials with no documented prefix and
no keyword next to them (for example a bare 40-character cloud secret) are
missed unless they also trip the ``opaque_blob`` encoding check.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from krewkal.guard.encoding import shannon_entropy
from krewkal.guard.views import TextView, plain_view

GENERIC_MIN_ENTROPY = 3.0


@dataclass(frozen=True, slots=True)
class SecretDetector:
    """One credential format. ``group`` selects the part of the match to redact."""

    secret_type: str
    pattern: re.Pattern[str]
    group: int = 0


def _d(secret_type: str, pattern: str, group: int = 0, flags: int = 0) -> SecretDetector:
    return SecretDetector(secret_type, re.compile(pattern, flags), group)


# Order is priority: when matches overlap, the earlier detector wins.
DETECTORS: tuple[SecretDetector, ...] = (
    _d(
        "private_key",
        r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
        r"(?:[\s\S]{0,12000}?-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
        r"|[A-Za-z0-9+/=:\-\s]{0,8000})",
    ),
    # AWS issues base32 ids, but a key id typed with other digits is still a key id, not
    # a generic secret; the recorder's scrubber already reads [0-9A-Z] the same way.
    _d("aws_access_key_id", r"\b(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b"),
    _d(
        "aws_secret_access_key",
        r"(?i:aws_?secret_?(?:access_?)?key)[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9/+]{40})(?![A-Za-z0-9/+])",
        1,
    ),
    _d("github_token", r"\bgh[pousr]_[A-Za-z0-9]{36,251}\b"),
    _d("github_token", r"\bgithub_pat_[A-Za-z0-9_]{22,255}\b"),
    _d("gitlab_token", r"\bgl(?:pat|dt|ptt|rt|cbt|oas)-[A-Za-z0-9_\-]{20,}"),
    _d("slack_token", r"\bxox[abposre]-[A-Za-z0-9\-]{10,}"),
    _d(
        "slack_webhook",
        r"https://hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_\-]{20,}",
    ),
    _d("stripe_key", r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),
    _d("anthropic_api_key", r"\bsk-ant-[A-Za-z0-9_\-]{20,}"),
    _d("openai_api_key", r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,}"),
    _d("google_api_key", r"\bAIza[0-9A-Za-z_\-]{35}(?![0-9A-Za-z_\-])"),
    _d("npm_token", r"\bnpm_[A-Za-z0-9]{36}\b"),
    _d("pypi_token", r"\bpypi-[A-Za-z0-9_\-]{50,}"),
    _d("huggingface_token", r"\bhf_[A-Za-z0-9]{30,}\b"),
    _d("jwt", r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
    _d(
        "url_credentials",
        r"\b[a-zA-Z][a-zA-Z0-9+.\-]{1,20}://[^\s:/@]{1,64}:([^\s:/@]{3,128})@[^\s/@]+",
        1,
    ),
    _d(
        "generic_secret",
        r"(?i)\b[A-Z0-9_.\-]{0,40}(?:password|passwd|passphrase|pwd|secret|token|api[_\-]?key"
        r"|apikey|access[_\-]?key|private[_\-]?key|client[_\-]?secret|auth[_\-]?key|credentials?)"
        r"[\"']?\s*(?::|=|:=|=>)\s*([\"']?)([^\s\"'`,;]{8,200})\1",
        2,
    ),
)

_PLACEHOLDER = re.compile(
    r"(?i)x{4,}|\*{3,}|<[^>]*>|\$\{|\{\{|example|changeme|placeholder|your[_\-]|redacted"
    r"|dummy|sample|^\$|\(|\[|\.\.\.|^none$|^null$|^true$|^false$|^env\b|^os\.|^process\."
)


#: ``AKIAXXXXXXXXXXXXXXXX``: a documentation placeholder, not a key id. Only an id whose
#: whole body is ``X`` is skipped, so a real id that happens to hold a run of ``X`` is
#: still redacted.
_AWS_PLACEHOLDER = re.compile(r"X{16}")
_AWS_KEY_ID = "aws_access_key_id"

# Detectors anchored on a keyword rather than a vendor prefix. Their value must
# not look like a placeholder and must have some entropy.
_KEYWORD_ANCHORED = frozenset({"generic_secret", "aws_secret_access_key", "url_credentials"})


@dataclass(frozen=True, slots=True)
class SecretHit:
    """A detected secret, as a half-open span in the original text."""

    secret_type: str
    start: int
    end: int


def _generic_ok(value: str) -> bool:
    if _PLACEHOLDER.search(value):
        return False
    if not any(c.isdigit() for c in value) and value.isalpha() and value.islower():
        return False  # a plain word such as "password: required"
    return shannon_entropy(value) >= GENERIC_MIN_ENTROPY


def _find_in_view(view: TextView) -> list[SecretHit]:
    found: list[tuple[int, int, int, str]] = []
    for prio, det in enumerate(DETECTORS):
        for m in det.pattern.finditer(view.text):
            start, end = m.span(det.group)
            if start < 0 or end <= start:
                continue
            if det.secret_type in _KEYWORD_ANCHORED and not _generic_ok(m.group(det.group)):
                continue
            if det.secret_type == _AWS_KEY_ID and _AWS_PLACEHOLDER.fullmatch(m.group()[4:]):
                continue
            found.append((start, end, prio, det.secret_type))
    found.sort(key=lambda t: (t[0], t[2], -(t[1] - t[0])))
    chosen: list[tuple[int, int, int, str]] = []
    for item in found:
        if chosen and item[0] < chosen[-1][1]:
            prev = chosen[-1]
            if item[2] < prev[2] or (item[2] == prev[2] and item[1] > prev[1]):
                chosen[-1] = item
            continue
        chosen.append(item)
    hits: list[SecretHit] = []
    for start, end, _prio, secret_type in chosen:
        o_start, o_end = view.span(start, end)
        hits.append(SecretHit(secret_type, o_start, o_end))
    return hits


def find_secrets(text: str) -> list[SecretHit]:
    """Find secrets in ``text``. Spans refer to ``text`` and do not overlap."""
    return _find_in_view(plain_view(text))


def redact(text: str) -> tuple[str, list[SecretHit]]:
    """Replace every detected secret with ``[redacted:<type>]``.

    Returns the redacted text and the hits, whose spans refer to the input.
    Runs until no secret is left, so a secret that only becomes visible after
    an earlier replacement is also removed (at most a few passes).
    """
    all_hits: list[SecretHit] = []
    current = text
    for _ in range(4):
        hits = find_secrets(current)
        if not hits:
            break
        if not all_hits:
            all_hits = hits
        parts: list[str] = []
        pos = 0
        for hit in hits:
            parts.append(current[pos : hit.start])
            parts.append(f"[redacted:{hit.secret_type}]")
            pos = hit.end
        parts.append(current[pos:])
        current = "".join(parts)
    return current, all_hits
