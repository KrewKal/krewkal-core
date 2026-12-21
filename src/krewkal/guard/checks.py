"""The safety checks: run every family over a text and turn findings into a verdict.

Entry points:

- ``check_text(text, field, channel)``: findings and a verdict for one field.
- ``check_post(subject, body, channel)``: the post-write path of post.md
  section 3 steps 4 and 5. Runs the checks on the original text, then
  redacts secrets. Delivery re-runs the same function on the stored
  (redacted) text, so a post that the current rules would withhold is
  withheld even if it passed on write.

Scoring (safety-checks.md section 7): the score is the sum, over distinct
families, of each family's weight, capped at 100. The channel maps the
score and the families to a verdict. Weights and thresholds are unmeasured
starting values until the false-alert harness sets them.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping

from krewkal.guard.encoding import EncodingHit, check_encoding
from krewkal.guard.patterns import match_families, rules_sha256
from krewkal.guard.result import (
    Channel,
    CheckedPost,
    Finding,
    Redaction,
    ScanResult,
    Verdict,
    stricter,
)
from krewkal.guard.secret_scan import find_secrets, redact
from krewkal.guard.unicode_checks import check_unicode, decode_tags
from krewkal.guard.views import folded_view, leet_view, plain_view, spaced_view

# Above this many characters a field is rejected without scanning. Posts are
# capped at 16 KiB and task files at 256 KiB before they reach the checks;
# this is a second line so no caller can hand the matcher unbounded input.
MAX_SCAN_CHARS = 300_000
# How deep decoded payloads are re-scanned (base64 inside base64).
MAX_DECODE_DEPTH = 2

# Weights of the non-pattern families (pattern weights live in patterns.py).
UNICODE_WEIGHTS: dict[str, int] = {
    "smuggled_chars": 60,
    "bidi_controls": 50,
    "invisible_chars": 30,
    "script_mix": 30,
}
ENCODING_WEIGHTS: dict[str, int] = {"encoded_text": 25, "opaque_blob": 15}
SECRET_WEIGHT = 25
LIMIT_WEIGHT = 100

# Score thresholds for the a2a channel (lowest score for each verdict).
FLAG_AT = 25
QUARANTINE_AT = 50
REJECT_AT = 100

# Families that fail a task file outright (task-file.md section 5).
TASK_FILE_BLOCKING = frozenset({"smuggled_chars", "bidi_controls", "invisible_chars"})


def _pattern_findings(
    text: str, field: str, decoded: bool, span: tuple[int, int] | None
) -> list[Finding]:
    folded = folded_view(text)
    views = (folded, spaced_view(text), leet_view(folded))
    seen: set[str] = set()
    out: list[Finding] = []
    for view in views:
        for hit in match_families(view.text):
            if hit.rule in seen:
                continue
            seen.add(hit.rule)
            start, end = span if span is not None else view.span(hit.start, hit.end)
            out.append(
                Finding(hit.family, "injection", hit.rule, hit.weight, field, start, end, decoded)
            )
    return out


def _encoding_findings(
    text: str, field: str, decoded: bool, span: tuple[int, int] | None
) -> tuple[list[Finding], list[tuple[str, tuple[int, int]]]]:
    plain = plain_view(text)
    secret_spans = [_to_view(plain.origin, h.start, h.end) for h in find_secrets(text)]
    hits: list[EncodingHit] = check_encoding(plain.text, skip=secret_spans)
    findings: list[Finding] = []
    payloads: list[tuple[str, tuple[int, int]]] = []
    for hit in hits:
        src = span if span is not None else plain.span(hit.start, hit.end)
        findings.append(
            Finding(
                hit.family,
                "encoding",
                hit.rule,
                ENCODING_WEIGHTS[hit.family],
                field,
                src[0],
                src[1],
                decoded,
            )
        )
        if hit.decoded:
            payloads.append((hit.decoded, src))
    return findings, payloads


def _to_view(origin: tuple[int, ...], start: int, end: int) -> tuple[int, int]:
    """Map a source span to the smallest view span covering it.

    ``origin`` is non-decreasing, so two binary searches are enough.
    """
    return (bisect_left(origin, start), bisect_left(origin, end))


def _scan(text: str, field: str, depth: int, span: tuple[int, int] | None) -> list[Finding]:
    decoded = depth > 0
    findings: list[Finding] = []
    payloads: list[tuple[str, tuple[int, int]]] = []
    for uhit in check_unicode(text):
        src = span if span is not None else (uhit.start, uhit.end)
        findings.append(
            Finding(
                uhit.family,
                "unicode",
                uhit.rule,
                UNICODE_WEIGHTS[uhit.family],
                field,
                src[0],
                src[1],
                decoded,
            )
        )
        if uhit.rule == "tag_characters":
            hidden = decode_tags(text[uhit.start : uhit.end])
            if hidden.strip():
                payloads.append((hidden, src))
    findings.extend(_pattern_findings(text, field, decoded, span))
    enc_findings, enc_payloads = _encoding_findings(text, field, decoded, span)
    findings.extend(enc_findings)
    payloads.extend(enc_payloads)
    if depth < MAX_DECODE_DEPTH:
        for payload, src in payloads:
            findings.extend(_scan(payload, field, depth + 1, src))
    return findings


def find_issues(text: str, field: str = "body") -> list[Finding]:
    """All findings for one field, secrets included. No verdict."""
    if len(text) > MAX_SCAN_CHARS:
        return [Finding("oversize", "limit", "oversize.1", LIMIT_WEIGHT, field, 0, len(text))]
    findings = _scan(text, field, 0, None)
    for hit in find_secrets(text):
        findings.append(
            Finding(
                "secret",
                "secret",
                f"secret.{hit.secret_type}",
                SECRET_WEIGHT,
                field,
                hit.start,
                hit.end,
            )
        )
    return findings


def score(findings: list[Finding] | tuple[Finding, ...]) -> tuple[int, tuple[str, ...]]:
    """Sum of the highest weight per family (capped at 100) and families by weight."""
    best: dict[str, int] = {}
    for f in findings:
        best[f.family] = max(best.get(f.family, 0), f.weight)
    families = tuple(sorted(best, key=lambda k: (-best[k], k)))
    return min(100, sum(best.values())), families


def verdict_for(findings: list[Finding] | tuple[Finding, ...], channel: Channel) -> ScanResult:
    """Combine findings into a ScanResult for ``channel``."""
    total, families = score(findings)
    if channel is Channel.TASK_FILE:
        if any(f.family in TASK_FILE_BLOCKING or f.kind == "limit" for f in findings):
            verdict = Verdict.REJECT
        elif findings:
            verdict = Verdict.FLAG
        else:
            verdict = Verdict.PASS
    else:
        verdict = Verdict.PASS
        if total >= FLAG_AT:
            verdict = Verdict.FLAG
        if total >= QUARANTINE_AT:
            verdict = Verdict.QUARANTINE
        if total >= REJECT_AT:
            verdict = Verdict.REJECT
        if any(f.kind == "limit" for f in findings):
            verdict = stricter(verdict, Verdict.REJECT)
    return ScanResult(verdict, total, families, tuple(findings))


def check_text(text: str, field: str = "body", channel: Channel = Channel.A2A) -> ScanResult:
    """Run the safety checks on one text and return the verdict."""
    return verdict_for(find_issues(text, field), channel)


def check_post(subject: str, body: str, channel: Channel = Channel.A2A) -> CheckedPost:
    """Check a post or lesson, then redact secrets (post.md section 3, steps 4 and 5).

    The verdict covers both fields together. The returned subject and body
    are the redacted text; when the verdict is ``reject`` the caller stores
    nothing.
    """
    findings = find_issues(subject, "subject") + find_issues(body, "body")
    result = verdict_for(findings, channel)
    redactions: list[Redaction] = []
    new_fields: dict[str, str] = {}
    for name, value in (("subject", subject), ("body", body)):
        if len(value) > MAX_SCAN_CHARS:
            new_fields[name] = value
            continue
        clean, hits = redact(value)
        new_fields[name] = clean
        redactions.extend(Redaction(name, h.secret_type, h.start, h.end) for h in hits)
    return CheckedPost(result, new_fields["subject"], new_fields["body"], tuple(redactions))


def check_fields(
    fields: Mapping[str, str], channel: Channel = Channel.A2A
) -> tuple[ScanResult, dict[str, str], tuple[Redaction, ...]]:
    """Check several named fields as one item, then redact secrets in each.

    Lessons use this: the title and every section entry are separate fields,
    and the verdict covers all of them together, as ``check_post`` does for a
    subject and a body. Returns the verdict, the redacted fields (same keys) and
    the redactions.
    """
    findings: list[Finding] = []
    for name, value in fields.items():
        findings += find_issues(value, name)
    result = verdict_for(findings, channel)
    cleaned: dict[str, str] = {}
    redactions: list[Redaction] = []
    for name, value in fields.items():
        if len(value) > MAX_SCAN_CHARS:
            cleaned[name] = value
            continue
        clean, hits = redact(value)
        cleaned[name] = clean
        redactions.extend(Redaction(name, h.secret_type, h.start, h.end) for h in hits)
    return result, cleaned, tuple(redactions)


RULES_SHA256 = rules_sha256()
"""Hash of the pattern rules shipped in this package (see patterns.rules_sha256)."""


def recheck_for_delivery(subject: str, body: str) -> ScanResult:
    """Re-run the current checks on a stored post or lesson (post.md section 4 step 2).

    The stored text is already redacted. A result whose ``withheld`` is set
    means the item is delivered as a withheld marker; otherwise
    ``delivered_label`` is the ``scan`` attribute of the quoted element.
    """
    return check_post(subject, body, Channel.A2A).scan
