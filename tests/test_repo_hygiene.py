"""Repository-wide text checks: ASCII, banned names and clean-room identifiers.

Names and identifiers are stored as SHA-256 hashes so this file does not write them.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".hypothesis",
        "__pycache__",
        "dist",
    }
)
# LICENSE is the verbatim Apache text; uv.lock is generated.
SKIP_FILES = frozenset({"LICENSE", "uv.lock", ".coverage", "coverage.xml"})
TEXT_SUFFIXES = frozenset({".md", ".json", ".yml", ".yaml", ".toml", ".py", ".txt", ".cfg", ""})

# SHA-256 of lowercased names that must not appear anywhere in this repository.
BANNED_NAME_HASHES = frozenset(
    {
        "d3ac671828ec8abced9a68a8835a7b13d69dc6dab3abafb0b6e77fe83be170c7",
        "7d0436662831748ea45a94e04bb6e952b482b02298808b707d2c930c09aaaa8a",
        "3dc27fd347c937d43433b805cf3218ff7f1088d880d15a918c15ad277484cf35",
    }
)

# SHA-256 of lowercased identifiers from the parts of the earlier internal guard
# package whose origin could not be confirmed (pattern family names, chain entry
# field names, the HMAC signer class). Those parts are clean-room rewrites
# (docs/adr/0002-clean-room-and-licence.md), so their identifiers must not appear
# here. The list was taken from that package's public contract document only.
CLEAN_ROOM_IDENTIFIER_HASHES = frozenset(
    {
        "fdfd51fc40ce473a1154dc8ca58dc0acae6a0a9e170f03830e6efeb3bcfde8e8",
        "557572ab09965b1dc8b67600d2c400f4b10593a889b0eeb3e0e726e3d86e4b46",
        "d77374737f834bf7652e5a72b20ea541ef007adb2b8617622963b970a2416e9a",
        "f042e2041692306dbb04916649117444cc4266f11da4099ba80814a7ca97c0f4",
        "950a07462364dcefb54995c667e970dfae6491ff7b16d4c4ae9d4df54dc6f2c7",
        "87288647dbe7ebf83d4bc695a98201b1225d5cbcf0828baf9922505cfbafd826",
        "1dbab6a702516639c2c34b49c62e52898b87e8b7e93694045dac3ea521e04edf",
        "90b279bbb6f26e0e11d084feb7308d84e24dc45d5a2ad3f48d1e7da401b3bcaa",
        "2d54757b82817254e4d8a83ca90caee9bff195fabcb39e4acc5dcd5bcd511d75",
        "44cf3202368c45707d0ad3ac4e79ebac8c712ca2fb96130c5205fec53aa7da69",
        "460e39ecb261d71a602c476505627c9dc9a73a84cd56332b5a38acfc09a5e24d",
        "681c8fcbc52e39eaded9878617325cfb9e13a2af44b4b20189e9a20890a8edd3",
        "cd7ffcb702b637b74c7f54872f62a8f06c2e9f8e93794c624f054bc428480c8c",
        "12332947c20141f6f24a6fdb5de7ea647723d1aeb4da1f5169d29b1d0e714367",
    }
)


def _text_files() -> Iterator[Path]:
    for path in sorted(ROOT.rglob("*")):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts) or not path.is_file():
            continue
        if path.name in SKIP_FILES or path.suffix not in TEXT_SUFFIXES:
            continue
        yield path


def _hashed_hits(text: str, pattern: str, hashes: frozenset[str]) -> set[str]:
    words = {w.lower() for w in re.findall(pattern, text)}
    return {w for w in words if hashlib.sha256(w.encode()).hexdigest() in hashes}


def test_text_files_found() -> None:
    names = {p.relative_to(ROOT).as_posix() for p in _text_files()}
    assert {"README.md", "SECURITY.md", "NOTICE", "docs/threat-model.md"} <= names


def test_text_is_ascii() -> None:
    bad = [
        p.relative_to(ROOT).as_posix()
        for p in _text_files()
        if not p.read_text(encoding="utf-8").isascii()
    ]
    assert not bad, f"non-ASCII text in {bad}"


def test_no_banned_names() -> None:
    bad = [
        p.relative_to(ROOT).as_posix()
        for p in _text_files()
        if _hashed_hits(p.read_text(encoding="utf-8"), r"[A-Za-z]+", BANNED_NAME_HASHES)
    ]
    assert not bad, f"banned name in {bad}"


#: Front-door documents that must match reality (launch plan P0-7).
TRUTH_DOCS = ("README.md", "SECURITY.md", "docs/STATUS.md")
#: Claims no evidence backs, or status that is no longer true. Matched case-insensitively.
BANNED_PHRASES = ("private repo", "fewer repeated", "babysitting", "redo the work", "savings")
#: The coverage gaps a reader must see on the README's first screen (lines 1-40).
README_FIRST_SCREEN_LINES = 40
COVERAGE_STATEMENTS = (
    "A fresh install records; blocking needs enforce.",
    "Kiro CLI fails open.",
    "Codex is configuration only.",
    "The Cursor agents window is not seen.",
)


def test_truth_docs_have_no_banned_phrases() -> None:
    hits = [
        f"{name}: {phrase!r}"
        for name in TRUTH_DOCS
        for phrase in BANNED_PHRASES
        if phrase in (ROOT / name).read_text(encoding="utf-8").lower()
    ]
    assert not hits, f"banned phrase in {hits}"


def test_readme_first_screen_states_the_coverage_gaps() -> None:
    lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
    first_screen = " ".join(line.strip() for line in lines[:README_FIRST_SCREEN_LINES])
    missing = [s for s in COVERAGE_STATEMENTS if s not in first_screen]
    assert not missing, f"README lines 1-{README_FIRST_SCREEN_LINES} lack {missing}"


def test_no_clean_room_identifiers() -> None:
    bad = [
        p.relative_to(ROOT).as_posix()
        for p in _text_files()
        if _hashed_hits(
            p.read_text(encoding="utf-8"), r"[A-Za-z_][A-Za-z0-9_]*", CLEAN_ROOM_IDENTIFIER_HASHES
        )
    ]
    assert not bad, f"identifier from a clean-room source in {bad}"
