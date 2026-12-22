"""``krewkal report`` and ``krewkal trial`` (docs/contracts/report.md, cli.md).

``report`` reads the signed recorder files directly, like ``verify``, so it works with the
daemon down. ``trial start`` and ``trial enforce`` go through the daemon, which runs the
presence check.
"""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from krewkal.core import rpc
from krewkal.core.paths import KrewkalHome, atomic_write

if TYPE_CHECKING:
    from krewkal.cli.commands import Out

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


def add_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    """Add ``report`` and ``trial`` to the main parser."""
    report = sub.add_parser(
        "report",
        parents=[common],
        help="near-miss digest from the signed recorder: blocks, pauses, caps, spend",
    )
    report.add_argument("--since", default="7d", help="7d, 24h, 30m, 2w or an ISO time")
    report.add_argument("--until", help="ISO time (default now)")
    report.add_argument("--run", dest="run_id", help="only this run")
    report.add_argument(
        "--summary",
        action="store_true",
        help="with --run: the short end-of-run summary instead of the full report",
    )

    trial = sub.add_parser(
        "trial", help="run every rule in shadow mode for some days, then see what it caught"
    )
    trial_sub = trial.add_subparsers(dest="trial_command", metavar="<trial command>")
    trial_sub.required = True
    start = trial_sub.add_parser(
        "start", parents=[common], help="start a shadow trial here (needs presence)"
    )
    start.add_argument("--days", type=int, default=7, help="trial length, 1 to 30 (default 7)")
    trial_sub.add_parser("status", parents=[common], help="the trial for this workspace")
    trial_sub.add_parser(
        "report", parents=[common], help="what KrewKal would have blocked or paused"
    )
    trial_sub.add_parser("end", parents=[common], help="end the trial now; rules enforce again")
    enforce = trial_sub.add_parser(
        "enforce",
        parents=[common],
        help="set chosen rules to enforce, apply the policy (needs presence), end the trial",
    )
    enforce.add_argument("rule_ids", nargs="*", metavar="RULE_ID")
    enforce.add_argument("--fired", action="store_true", help="every rule that fired in the trial")


def _now() -> datetime:
    return datetime.now(UTC)


def cmd_report(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal report``."""
    from krewkal.roi.report import build_report, parse_since, render_text  # noqa: PLC0415

    now = _now()
    if args.summary:
        return _summary(args, home, out)
    try:
        since = parse_since(args.since, now)
        until = parse_since(args.until, now) if args.until else now
    except ValueError:
        out.error("invalid_params", "--since and --until take 7d, 24h, 30m, 2w or an ISO time")
        return EXIT_USAGE
    doc = build_report(home.root, since=since, until=until, run_id=args.run_id, now=now)
    out.result(doc, render_text(doc))
    return EXIT_FAILED if doc["chain"]["verify"] == "fail" else EXIT_OK


def _summary(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal report --run <id> --summary``: the run summary, rebuilt from the chain."""
    from krewkal.recorder.ids import format_ts  # noqa: PLC0415
    from krewkal.roi.chain import load_chain  # noqa: PLC0415
    from krewkal.surfaces.summary import (  # noqa: PLC0415
        render_summary,
        summary_doc,
        tally_from_records,
    )

    if not args.run_id:
        out.error("invalid_params", "--summary needs --run <run_id>")
        return EXIT_USAGE
    view = load_chain(home.root)
    tally, resolved = tally_from_records(view.records, args.run_id)
    if not tally.records:
        out.error("invalid_params", f"no records of {args.run_id} in the flight recorder")
        return EXIT_FAILED
    doc = summary_doc(tally, resolved, now_ts=format_ts(_now()))
    doc["chain"] = view.summary()
    text = render_summary(doc)
    if view.status == "fail":
        text = (
            "Warning: the flight recorder does not verify; later records are not counted.\n" + text
        )
    out.result(doc, text)
    return EXIT_FAILED if view.status == "fail" else EXIT_OK


def _call(home: KrewkalHome, method: str, params: dict[str, Any], *, presence: bool = False) -> Any:
    from krewkal.cli.commands import call  # noqa: PLC0415

    return call(home, method, params, presence=presence)


def _workspace() -> str:
    return os.path.realpath(os.getcwd())


def _wait(out: Out) -> None:
    if not (out.as_json or out.quiet):
        out.stderr.write("Waiting for your approval in the system prompt...\n")


def _trial_and_policy(home: KrewkalHome, workspace: str) -> tuple[Any, dict[str, Any] | None]:
    """The latest trial and the approved policy, from the daemon or, if it is down, the chain."""
    from krewkal.core.runs import root_sha256  # noqa: PLC0415
    from krewkal.policy.policy_file import PolicyError, read_policy  # noqa: PLC0415
    from krewkal.roi import trial  # noqa: PLC0415
    from krewkal.roi.chain import load_chain  # noqa: PLC0415

    try:
        status = _call(home, "trial.status", {"workspace": workspace})
    except rpc.DaemonUnreachableError:
        status = None
    if status is not None:
        raw = status.get("trial")
        return (trial.Trial(**raw) if raw else None), status.get("policy")
    root_hash = root_sha256(workspace)
    found = None
    for record in load_chain(home.root).records:
        attrs = record.get("attrs", {})
        if attrs.get("krewkal.workspace.sha256") != root_hash:
            continue
        if record["type"] == "trial.started":
            found = trial.Trial(
                trial_id=attrs["krewkal.trial.id"],
                workspace_root=workspace,
                root_sha256=root_hash,
                started_at=record["ts"],
                ends_at=attrs["krewkal.trial.ends_at"],
                days=attrs["krewkal.trial.days"],
                policy_sha256=attrs.get("krewkal.policy.sha256", ""),
                policy_version=attrs.get("krewkal.policy.version", 0),
            )
        elif record["type"] == "trial.ended" and found is not None:
            found = trial.ended(
                found,
                datetime.fromisoformat(record["ts"].replace("Z", "+00:00")),
                str(attrs.get("krewkal.trial.end_reason")),
            )
    try:
        doc: dict[str, Any] | None = read_policy(Path(workspace)).doc
    except PolicyError:
        doc = None
    return found, doc


def _describe(item: dict[str, Any]) -> str:
    state = "running" if item["state"] == "active" else f"ended ({item['end_reason']})"
    return (
        f"Trial {item['trial_id']}: {state}. Every rule in shadow mode from "
        f"{item['started_at']} until {item['ended_at'] or item['ends_at']}."
    )


def cmd_trial(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal trial start|status|report|end|enforce``."""
    from krewkal.roi import trial  # noqa: PLC0415
    from krewkal.roi.chain import load_chain  # noqa: PLC0415

    workspace = _workspace()
    sub = args.trial_command
    if sub == "start":
        _wait(out)
        item = _call(
            home, "trial.start", {"workspace": workspace, "days": args.days}, presence=True
        )
        out.result(
            item,
            _describe(item)
            + "\nCaps, deadlines, kill and self-protection still apply."
            + "\nSee what it catches any time with 'krewkal trial report'.",
        )
        return EXIT_OK
    if sub == "end":
        item = _call(home, "trial.end", {"workspace": workspace})
        out.result(item, _describe(item) + " Rules are back to their applied modes.")
        return EXIT_OK
    found, policy_doc = _trial_and_policy(home, workspace)
    if found is None:
        out.error("invalid_params", "no trial has been started in this workspace")
        return EXIT_FAILED
    if sub == "status":
        out.result(found.to_json(), _describe(found.to_json()))
        return EXIT_OK
    doc = trial.trial_report(load_chain(home.root).records, found, policy_doc)
    if sub == "report":
        out.result(doc, trial.render_trial_report(doc))
        return EXIT_OK
    return _enforce(args, home, out, workspace, doc)


def _enforce(
    args: argparse.Namespace, home: KrewkalHome, out: Out, workspace: str, doc: dict[str, Any]
) -> int:
    from krewkal.policy.policy_file import (  # noqa: PLC0415
        POLICY_REL_PATH,
        PolicyError,
        parse_policy,
    )
    from krewkal.roi import trial  # noqa: PLC0415

    chosen = list(dict.fromkeys(args.rule_ids))
    if args.fired:
        chosen += [r["rule_id"] for r in doc["rules"] if r["rule_id"] not in chosen]
    if not chosen:
        out.error("invalid_params", "name the rules to enforce, or pass --fired")
        return EXIT_USAGE
    path = Path(workspace) / POLICY_REL_PATH
    try:
        before = path.read_text(encoding="utf-8")
        text, version = trial.enforce_edit(before, chosen)
        loaded = parse_policy(text.encode("utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        out.error("invalid_params", f"cannot read {path}: {type(exc).__name__}")
        return EXIT_FAILED
    except (trial.EnforceError, PolicyError) as exc:
        out.error("invalid_params", f"could not edit the policy safely: {exc}")
        return EXIT_FAILED
    modes = {str(r["id"]): r.get("mode") for r in loaded.doc.get("rules", [])}
    if any(modes.get(rule) != "enforce" for rule in chosen) or loaded.version != version:
        out.error("invalid_params", "the edited policy did not come out as expected")
        return EXIT_FAILED
    atomic_write(path, text, mode=0o644)
    _wait(out)
    try:
        applied = _call(home, "policy.apply", {"workspace": workspace}, presence=True)
    except (rpc.RpcError, rpc.DaemonUnreachableError):
        atomic_write(path, before, mode=0o644)
        raise
    ended = None
    if doc["trial"]["state"] == "active":
        ended = _call(
            home,
            "trial.end",
            {"workspace": workspace, "reason": "enforced", "rules_enforced": chosen},
        )
    value = {"enforced": chosen, "policy": applied, "trial": ended}
    out.result(
        value,
        f"Enforcing {', '.join(chosen)}. Applied policy version {applied['policy_version']}."
        + (" The trial has ended." if ended else ""),
    )
    return EXIT_OK
