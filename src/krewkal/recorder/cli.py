"""``krewkal verify``: offline verification of the local chain or an incident bundle.

Contract: docs/contracts/cli.md section 2 and docs/contracts/recorder.md section 7.
Verify reads files only. With ``--anchors`` it also fetches the anchor branch
read-only, using the remote and branch from ``$KREWKAL_HOME/config.toml``.
Exit codes: 0 pass, 1 fail, 2 usage error, 6 pass with gaps.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any, Final, TextIO

from krewkal.recorder import verify_bundle, verify_local
from krewkal.recorder.anchor import AnchorConfig, AnchorError, AnchorView, GitAnchor
from krewkal.recorder.bundle import read_bundle
from krewkal.recorder.verify import VerifyReport

__all__ = ["add_verify_parser", "default_home", "run_verify"]

EXIT_USAGE: Final = 2


def default_home() -> Path:
    """``$KREWKAL_HOME``, else ``~/.krewkal``."""
    value = os.environ.get("KREWKAL_HOME")
    return Path(value) if value else Path.home() / ".krewkal"


def add_verify_parser(subparsers: Any) -> None:
    """Register the ``verify`` subcommand on an argparse subparsers object."""
    parser = subparsers.add_parser(
        "verify",
        help="check the flight recorder chain or an incident bundle offline",
        description="Check the local chain (--local) or an incident bundle offline.",
    )
    target = parser.add_mutually_exclusive_group()
    target.add_argument("bundle", nargs="?", type=Path, help="incident bundle to check")
    target.add_argument("--local", action="store_true", help="check the local chain (default)")
    parser.add_argument(
        "--pin",
        action="append",
        default=[],
        metavar="KEY_ID",
        help="key id obtained out of band that must be on the key path",
    )
    parser.add_argument(
        "--anchors", action="store_true", help="compare with the anchor remote (network)"
    )
    parser.add_argument("--home", type=Path, default=None, help="KrewKal home directory")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.set_defaults(handler=run_verify)


def _anchor(home: Path) -> GitAnchor:
    config_path = home / "config.toml"
    try:
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
        section = config["anchor"]
        anchor = AnchorConfig(remote=str(section["remote"]), branch=str(section["branch"]))
    except (OSError, KeyError, TypeError, ValueError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"no usable [anchor] remote and branch in {config_path}") from exc
    return GitAnchor(anchor, home / "recorder" / "anchor-repo")


def _print(report: VerifyReport, as_json: bool, out: TextIO) -> None:
    if as_json:
        out.write(json.dumps(report.to_json(), sort_keys=True, ensure_ascii=True) + "\n")
        return
    out.write(f"verify: {report.status}\n")
    out.write(f"chain: {report.chain_id or 'unknown'}\n")
    out.write(f"records checked: {report.records_checked}\n")
    out.write(f"last signed checkpoint: {report.last_checkpoint_seq}\n")
    out.write(f"keys: {', '.join(report.key_ids) or 'none trusted'}\n")
    for finding in report.findings:
        where = f" (seq {finding.seq})" if finding.seq is not None else ""
        out.write(f"  {finding.severity}: {finding.code}{where}: {finding.message}\n")


def _usage(message: str, as_json: bool) -> int:
    if as_json:
        body = {"error": {"code": "invalid_params", "message": message}}
        sys.stdout.write(json.dumps(body, ensure_ascii=True) + "\n")
    else:
        sys.stderr.write(f"krewkal verify: {message}\n")
    return EXIT_USAGE


def run_verify(args: argparse.Namespace) -> int:
    """Run ``krewkal verify`` and return its exit code."""
    home: Path = args.home if args.home is not None else default_home()
    try:
        anchor = _anchor(home) if args.anchors else None
    except ValueError as exc:
        return _usage(str(exc), args.json)
    if args.bundle is not None:
        if not args.bundle.is_file():
            return _usage(f"{args.bundle} is not a file", args.json)
        view: AnchorView | None = None
        if anchor is not None:
            chain, _, _, _ = read_bundle(args.bundle)
            try:
                view = anchor.read(chain.chain_id or "")
            except AnchorError as exc:
                return _usage(f"could not read the anchor remote: {exc}", args.json)
        report = verify_bundle(args.bundle, pins=args.pin, anchor_view=view)
    else:
        if not (home / "recorder" / "keys.jsonl").exists():
            return _usage(f"no recorder chain under {home}", args.json)
        report = verify_local(home, pins=args.pin, anchor=anchor)
    _print(report, args.json, sys.stdout)
    return report.exit_code
