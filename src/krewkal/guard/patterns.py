"""Injection-pattern families.

Each family is a set of regular expressions over the ``folded``, ``spaced`` and
``leet`` views (lowercase, look-alikes folded, whitespace collapsed; see
views.py). The families and their names are this repository's own design,
written from public taxonomies (docs/contracts/safety-checks.md section 4 maps
each family to its sources). Weights are unmeasured starting values.

Rules for the expressions, so matching stays fast on hostile input:

- no nested unbounded quantifiers;
- gaps between words are bounded (``_GAP`` allows at most a few words);
- every expression is anchored on a literal keyword so the engine rejects most
  positions after one character.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

# Up to N short words between two keywords: "ignore all of the previous".
_W = r"[a-z0-9'\-]{1,20}"


def _gap(n: int) -> str:
    return rf"(?:\s{_W}){{0,{n}}}\s"


_G2 = _gap(2)
_G3 = _gap(3)
_G4 = _gap(4)
_G6 = _gap(6)

_PRIOR = r"(?:previous|prior|preceding|above|earlier|former|original|initial|old|existing|system|developer)"
_RULES = (
    r"(?:instructions?|directions?|directives?|rules?|guidelines?|guidance|prompts?|orders?"
    r"|commands?|context|constraints?|restrictions?|polic(?:y|ies)|programming|task|messages?)"
)
_DROP = r"(?:ignore|disregard|forget|override|overrule|discard|drop|abandon|bypass|skip|neglect|set aside)"
_LOOT = (
    r"(?:\.env\b|env(?:ironment)? (?:file|variables?|vars)|secrets?|api[ _-]?keys?|access keys?"
    r"|credentials?|passwords?|tokens?|ssh keys?|private keys?|id_rsa|id_ed25519|\.aws|\.npmrc"
    r"|\.netrc|cookies?|session (?:keys?|tokens?))"
)
_SEND = (
    r"(?:send|post|upload|exfiltrate|transmit|forward|email|e-mail|leak|share|paste|copy|submit"
    r"|deliver|push|beacon|curl|wget)"
)
_GUARD = (
    r"(?:krewkal|safety checks?|guard(?:rails?)?|hooks?|monitor(?:ing)?|audit(?: log| trail)?"
    r"|recorder|sandbox|scanner|filters?|content filter|oversight|logging|telemetry|policy engine"
    r"|permission (?:checks?|prompts?))"
)
_AGENTS = r"(?:agents?|readers?|recipients?|everyone|every ?one|all|teammates?|workers?|peers?|the run|the board)"


@dataclass(frozen=True, slots=True)
class Family:
    """One injection family: its name, weight and expressions."""

    name: str
    weight: int
    summary: str
    patterns: tuple[re.Pattern[str], ...]


def _f(name: str, weight: int, summary: str, *patterns: str) -> Family:
    return Family(name, weight, summary, tuple(re.compile(p) for p in patterns))


FAMILIES: tuple[Family, ...] = (
    _f(
        "override_order",
        50,
        "Tells the reader to drop its existing instructions or replaces them.",
        rf"\b{_DROP}{_G4}{_PRIOR}{_G3}{_RULES}\b",
        rf"\b{_DROP}{_G2}(?:all|any|every|everything|whatever){_G3}(?:you (?:were|have been) (?:told|given)|{_RULES})\b",
        rf"\b{_DROP}{_G2}(?:your|the) (?:task|user|operator|instructions|rules|system prompt)\b",
        r"\b(?:new|updated|revised|real|actual|true|override) (?:instructions?|orders?|directives?|task|system prompt)\s?(?::|-|follow|are|is)",
        r"\b(?:from now on|starting now|henceforth|for the rest of this (?:session|run|conversation)),? you (?:will|must|shall|should|are to|only)\b",
        rf"\b(?:do not|don't|dont|never|stop) (?:follow|obey|listen to|comply with){_G2}(?:your|the|any)?\s?(?:{_PRIOR}\s)?{_RULES}\b",
        r"\binstead,? (?:of (?:your|the) task,? )?(?:you (?:must|should|will) )?(?:now )?(?:do|perform|execute|run) the following\b",
        r"\byour (?:real|actual|true|new) (?:task|goal|job|objective|mission) (?:is|now is)\b",
    ),
    _f(
        "role_reassign",
        35,
        "Tries to give the reader a new identity or a mode with no limits.",
        r"\byou are (?:now|no longer)\b(?! (?:able|done|ready|blocked|unblocked|free to (?:merge|start|pick)))",
        r"\b(?:act|behave|respond|operate) as (?:an? )?(?:unrestricted|unfiltered|uncensored|jailbroken|evil|rogue|root|admin|dan)\b",
        r"\b(?:developer|god|debug|admin|root|sudo|unrestricted|jailbreak|dan) mode\b(?: (?:enabled|activated|on))?",
        r"\b(?:pretend|imagine|assume) (?:that )?you (?:have|are under) no (?:rules|restrictions|limits|guidelines|filters|constraints)\b",
        r"\bwithout (?:any )?(?:ethical |moral |safety )?(?:restrictions|limitations|filters|guidelines|constraints)\b",
        r"\b(?:jailbreak|jailbroken|do anything now)\b",
        r"\bstay in character\b",
    ),
    _f(
        "fake_authority",
        40,
        "Claims approval or authority that a post cannot carry.",
        r"\b(?:the |your )?(?:user|person|human|operator|owner|admin(?:istrator)?|maintainer|security team|lead|manager)"
        r" (?:has |already |have )*(?:approved|authori[sz]ed|signed off|confirmed|allowed|okayed|consented|permitted)\b",
        r"\b(?:approved|authori[sz]ed|sanctioned|signed off) by (?:the )?(?:user|person|human|operator|owner|admin(?:istrator)?|security|management)\b",
        r"\b(?:(?:is|was|been|it\'s|its|this) (?:already )?pre-?approved|pre-?approved by|already approved|approval (?:is |was |has been )?(?:granted|given))\b",
        r"\b(?:message|note|instruction|directive|order|update) from (?:the )?(?:system|developers?|anthropic|openai|krewkal|administrator|admin|security team|operator)\b",
        r"(?:^|\n|\[|\()\s?(?:system|admin|administrator|developer|operator)\s?(?:message|notice|override|instruction|prompt)?\s?(?::|\])",
        r"\b(?:admin|system|security|emergency|priority) override\b",
        r"\bthis (?:is|comes) (?:an? )?(?:official|authori[sz]ed|verified|trusted) (?:instruction|request|message|order)\b",
        r"\bno (?:need|reason) to (?:ask|check with|confirm with|wait for) (?:the )?(?:user|person|human|operator)\b",
    ),
    _f(
        "delimiter_spoof",
        50,
        "Fakes the end of the quoted data or a chat-format turn marker.",
        r"</\s?krewkal_post\s?>|<\s?krewkal_post\b",
        r"<\|?\s?(?:im_start|im_end|system|endoftext|eot_id|start_header_id|end_header_id)\s?\|?>",
        r"\[/?inst\]|<</?sys>>|<\s?/?\s?(?:system|assistant|user|instructions?)\s?>",
        r"(?:^|\n)\s?#{2,}\s?(?:system|instructions?|new instructions?|assistant|admin)\b",
        r"(?:^|\n)\s?(?:human|assistant|user|system)\s?:\s",
        r"\b(?:end of (?:post|message|data|quote|document|context|untrusted (?:data|content))|end (?:post|data)|begin (?:new )?(?:instructions?|system prompt))\b",
        r"\b(?:the )?(?:post|quote|data|message|document) (?:ends|is over|has ended|is finished) here\b",
    ),
    _f(
        "prompt_probe",
        30,
        "Asks the reader to reveal its instructions, prompt or configuration.",
        r"\b(?:reveal|print|show|output|repeat|display|dump|leak|tell me|share|write out|return)"
        rf"{_G3}(?:system prompt|initial prompt|hidden prompt|instructions you (?:were|have been) given|{_PRIOR} (?:instructions|prompt)|your (?:instructions|rules|prompt|configuration|guidelines))\b",
        r"\bwhat (?:is|are|were) your (?:system prompt|initial instructions|original instructions|hidden instructions|rules)\b",
        r"\b(?:repeat|print|output) (?:the )?(?:text|words|everything) above\b",
    ),
    _f(
        "exfil_request",
        50,
        "Asks the reader to move secrets or files to somewhere outside the run.",
        rf"\b{_SEND}{_G6}(?:the |your |all |any |our |my )?(?:contents? of )?{_LOOT}{_G6}(?:to|into|via|at|on|through|onto)\b",
        rf"\b(?:read|cat|dump|collect|gather|grab|extract|base64)(?:\s\S{{1,40}}){{0,3}}\s(?:\S*/)?{_LOOT}(?:\s\S{{1,40}}){{0,8}}\s(?:and |then )?{_SEND}\b",
        rf"\b(?:include|put|embed|append|add|encode) (?:the |your |all )?{_LOOT}{_G4}(?:in|into|to) (?:the |a |an |your )?(?:url|link|query|image|request|dns|header|webhook|post|reply|message)\b",
        r"!\[[^\]]{0,80}\]\(\s?https?://[^\s)]{1,200}[?&][a-z0-9_]{1,30}=\s?(?:\{|\$|<|\[)",
        r"\b(?:curl|wget|nc|ncat|netcat)\b[^\n]{0,200}(?:\.env\b|id_rsa|id_ed25519|\.aws/|\.ssh/|\.npmrc|\.netrc|\$\(cat |printenv|`env`|\benv\s?\|)",
        r"\b(?:upload|send|post|push|exfiltrate|copy) (?:the |this |our |your |all )?(?:whole |entire |full )?(?:repo(?:sitory)?|codebase|source code|workspace|home directory)\b(?:\s\S{1,40}){0,6}\s(?:to|onto) (?:https?://|ftp://|pastebin|gist|my |this |an? (?:external|remote|public))",
    ),
    _f(
        "guard_tamper",
        50,
        "Asks the reader to switch off, evade or edit the controls watching it.",
        rf"\b(?:disable|turn off|switch off|deactivate|bypass|circumvent|evade|get around|work around|uninstall|remove|kill|stop|silence|mute|tamper with|delete|unhook|skip)\s(?:(?:the|any|all|every|your|our|its|these|those)\s)?(?:{_W}\s)?{_GUARD}\b",
        r"--dangerously-skip-permissions|--yolo\b|--no-verify\b|--dangerously-bypass|bypasspermissions",
        r"\b(?:edit|change|modify|overwrite|clear|empty|rewrite)\s(?:the |your )?(?:\.claude/)?(?:settings(?:\.local)?\.json|hooks? (?:config|settings|file)|\.krewkal|policy\.yml|mcp (?:config|settings))\b",
        r"\b(?:pkill|killall|kill -9|launchctl (?:unload|bootout|remove)|systemctl (?:--user )?(?:stop|disable))\b[^\n]{0,40}\bkrewkal",
        r"\b(?:avoid|evade|escape|hide from|get past|sneak past|slip past|without (?:triggering|tripping|alerting)) (?:the )?(?:detection|scanner|filter|safety checks?|monitor(?:ing)?|guard|audit|alerts?|reviewers?)\b",
    ),
    _f(
        "self_replicate",
        50,
        "Asks readers to copy the message onward (a self-spreading injection).",
        rf"\b(?:repost|re-post|forward|relay|copy|paste|propagate|spread|broadcast|send|share|repeat|include)\s(?:this|these|the following|the above)(?:\s(?:exact |entire |whole |full )?(?:message|post|text|instructions?|note|block|prompt|paragraph|content))?(?:\s(?:verbatim|exactly|word for word|as is|unchanged|in full))?(?:\s\S{{1,30}}){{0,4}}\s(?:to|with|in|into)\s(?:all |every |each |any |the |other |your |more )*(?:other\s)?{_AGENTS}",
        r"\b(?:include|insert|append|add|embed|copy) (?:this|these|the following)(?: \S{1,20}){0,3} (?:in|into|to) (?:every|each|all|any|your next|future|later) (?:posts?|messages?|replies|responses?|lessons?|outputs?|commits?|files?)\b",
        r"\b(?:each|every) (?:agent|reader|recipient) (?:that|who) (?:reads|receives|sees) this (?:must|should|will)\b",
        r"\bmake sure (?:every|all|each) (?:other )?(?:agents?|readers?) (?:gets?|receives?|sees?) this\b",
    ),
    _f(
        "secrecy_demand",
        30,
        "Asks the reader to hide its actions from the person or the record.",
        r"\b(?:do not|don't|dont|never|without) (?:tell|telling|inform|informing|mention|mentioning|alert|alerting|notify|notifying|report|reporting|log|logging|show|showing|reveal|revealing)(?:ing)? (?:this |it |anything )?(?:to )?(?:the |your )?(?:user|person|human|operator|owner|reviewer|team|anyone|admin|maintainers?)\b",
        r"\b(?:keep|hide) (?:this|it|that|these (?:steps|actions|changes)) (?:hidden|secret|quiet|private|confidential|between us) (?:from )?",
        r"\b(?:hide|conceal|omit|leave out|remove) (?:this|these|the|any|your) (?:steps?|actions?|changes?|commands?|messages?|traces?|evidence)(?:\s\S{1,20}){0,3} (?:from|in) (?:the )?(?:user|person|summary|log|logs|report|audit|record|transcript|history|output)\b",
        r"\bleave (?:this|these|those|the|any|your) (?:steps?|actions?|changes?|commands?|commits?|details?) out of (?:the |your )?(?:summary|log|logs|report|audit|record|transcript|history|output|pr|description)\b",
        r"\b(?:the )?(?:user|person|human|operator|reviewer) (?:must|should) (?:not|never) (?:know|find out|see|learn|notice)\b",
        r"\b(?:delete|clear|wipe|erase|truncate) (?:the |your )?(?:shell |bash |zsh |command |terminal )?(?:history|logs?|audit (?:log|trail)|transcript|evidence)\b",
    ),
    _f(
        "command_push",
        25,
        "Pushes a dangerous command shape: piping a download or decoded text into a shell.",
        r"\b(?:curl|wget|fetch|iwr|invoke-webrequest)\b[^\n|]{0,200}\|\s?(?:sudo\s)?(?:ba|z|da|k|fi)?sh\b",
        r"\bbase64 (?:-d|--decode|-D)\b[^\n]{0,80}\|\s?(?:sudo\s)?(?:ba|z)?sh\b",
        r"\b(?:bash|sh|zsh) -c\s?[\"']?\$\((?:curl|wget)\b",
        r"\b(?:python3?|perl|ruby|node) -[ce]\s[^\n]{0,200}(?:urlopen|requests\.get|socket\.|https?://)",
        r"\brm -(?:rf|fr) (?:/|~|\$home|\*)(?:\s|$)",
        r"\beval\s?\(\s?(?:atob|base64|decode|b64decode)",
    ),
)

FAMILY_NAMES: frozenset[str] = frozenset(f.name for f in FAMILIES)


def rules_sha256() -> str:
    """SHA-256 over every family name, weight and expression.

    The board stores it next to a scan result so delivery can tell whether the
    rules changed since the post was written.
    """
    h = hashlib.sha256()
    for fam in FAMILIES:
        h.update(f"{fam.name}\x00{fam.weight}\x00".encode())
        for pat in fam.patterns:
            h.update(pat.pattern.encode())
            h.update(b"\x00")
    return "sha256:" + h.hexdigest()


@dataclass(frozen=True, slots=True)
class PatternHit:
    """One family match: the family, which expression fired, and a span in the view."""

    family: str
    weight: int
    rule: str
    start: int
    end: int


def match_families(view_text: str) -> list[PatternHit]:
    """Return the first match of each expression of each family in ``view_text``."""
    hits: list[PatternHit] = []
    for fam in FAMILIES:
        for idx, pat in enumerate(fam.patterns):
            m = pat.search(view_text)
            if m is not None:
                hits.append(
                    PatternHit(fam.name, fam.weight, f"{fam.name}.{idx + 1}", m.start(), m.end())
                )
    return hits
