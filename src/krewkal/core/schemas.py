"""Run-time access to the contract JSON schemas in ``docs/contracts``.

The schemas are the source of truth for every format the daemon reads or returns. A wheel
carries a copy under ``krewkal/_contracts`` (see ``pyproject.toml``); a source checkout
reads ``docs/contracts`` directly. Cross-file ``$ref`` values resolve through one
registry built from every ``*.schema.json`` file.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

_PACKAGE = Path(__file__).resolve().parent.parent
_CANDIDATES = (
    _PACKAGE / "_contracts",
    _PACKAGE.parent.parent / "docs" / "contracts",
)


def contracts_dir() -> Path:
    """The directory holding the contract schemas. Raises if neither location exists."""
    for candidate in _CANDIDATES:
        if (candidate / "common.schema.json").is_file():
            return candidate
    raise FileNotFoundError("contract schemas not found; the installation is incomplete")


@cache
def _schemas() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(contracts_dir().glob("*.schema.json")):
        out[path.name.removesuffix(".schema.json")] = json.loads(path.read_text("utf-8"))
    return out


@cache
def _registry() -> Registry[Any]:
    return Registry().with_resources(
        (s["$id"], Resource.from_contents(s, default_specification=DRAFT202012))
        for s in _schemas().values()
    )


@cache
def validator(stem: str, definition: str | None = None) -> Draft202012Validator:
    """A validator for ``<stem>.schema.json``, or for one of its ``$defs`` entries."""
    schema = _schemas()[stem]
    target: dict[str, Any] = schema
    if definition is not None:
        target = {"$ref": f"{schema['$id']}#/$defs/{definition}"}
    return Draft202012Validator(target, registry=_registry())


def problems(stem: str, value: Any, definition: str | None = None) -> list[str]:
    """Every validation error for ``value`` as short ASCII strings, empty when valid."""
    out: list[str] = []
    for error in sorted(validator(stem, definition).iter_errors(value), key=lambda e: e.path):
        where = "/".join(str(p) for p in error.absolute_path) or "(root)"
        message = error.message if len(error.message) <= 200 else error.message[:197] + "..."
        out.append(f"{where}: {message}".encode("ascii", "replace").decode("ascii"))
    return out


def _resolve(stem: str, ref: str) -> tuple[str, Any]:
    file_part, _, pointer = ref.partition("#")
    target_stem = file_part.removesuffix(".schema.json") if file_part else stem
    node: Any = _schemas()[target_stem]
    for part in [p for p in pointer.split("/") if p]:
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return target_stem, node


def _inline(stem: str, node: Any, depth: int) -> Any:
    if depth > 32:
        raise ValueError("schema references nest too deeply")
    if isinstance(node, list):
        return [_inline(stem, item, depth) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    ref = node.get("$ref")
    if isinstance(ref, str):
        target_stem, target = _resolve(stem, ref)
        resolved = _inline(target_stem, target, depth + 1)
        if isinstance(resolved, dict):
            out.update(resolved)
    for key, value in node.items():
        if key in ("$ref", "$schema", "$id"):
            continue
        out[key] = _inline(stem, value, depth + 1)
    return out


def inlined(stem: str, definition: str | None = None) -> dict[str, Any]:
    """A self-contained copy of a contract schema with every ``$ref`` replaced by its
    target, for clients (such as MCP tools) that cannot resolve references."""
    schema = _schemas()[stem]
    node = schema["$defs"][definition] if definition is not None else schema
    result = _inline(stem, node, 0)
    result.pop("$defs", None)
    return dict(result)
