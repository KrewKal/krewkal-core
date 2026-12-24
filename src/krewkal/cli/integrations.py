"""``krewkal box ...`` and ``krewkal judge ...`` (docs/contracts/cli.md, box.md, judge.md).

``box run`` asks the daemon for a launch spec (the daemon runs the presence check, the Box
checks and writes the profile), runs Box in this terminal with that environment, and then
asks the daemon for a final ingest of Box's records. Everything that changes config, keys or
the decider install goes through the daemon; this module only prompts and prints.
"""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any

from krewkal.core.paths import KrewkalHome
from krewkal.integrations.decider.install import DEFAULT_MODEL, LICENCE_NOTICE

if TYPE_CHECKING:
    from krewkal.cli.commands import Out

INSTALL_POLL_S = 2.0


def add_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    """Add the ``box`` and ``judge`` command trees."""
    box = sub.add_parser("box", help="run an agent tool in Strands Box (a preview)")
    box_sub = box.add_subparsers(dest="box_command", metavar="<box command>", required=True)
    prof = box_sub.add_parser("profile", parents=[common], help="generate the Box profile")
    prof.add_argument("tool", help="claude, codex or kiro")
    prof.add_argument("--run-id")
    prof.add_argument("--print", action="store_true", help="print the files, write nothing")
    run = box_sub.add_parser(
        "run", parents=[common], help="run the tool in Box for this run (needs presence)"
    )
    run.add_argument("tool", help="claude, codex or kiro")
    run.add_argument("--run-id")
    run.add_argument("args", nargs=argparse.REMAINDER, help="arguments for the tool, after --")
    ing = box_sub.add_parser("ingest", parents=[common], help="read Box's records again")
    ing.add_argument("tool")
    ing.add_argument("records_path", nargs="?")
    ing.add_argument("--run-id")

    judge = sub.add_parser("judge", help="manage judge profiles and the local decider (a preview)")
    judge_sub = judge.add_subparsers(dest="judge_command", metavar="<judge command>", required=True)
    judge_sub.add_parser("list", parents=[common], help="profiles and their state")
    add = judge_sub.add_parser("add", parents=[common], help="add a profile (needs presence)")
    add.add_argument("name")
    add.add_argument(
        "--type", required=True, choices=["anthropic", "openai_compatible", "bedrock", "decider"]
    )
    add.add_argument("--model", required=True)
    add.add_argument("--key-ref", help="keychain:<service>/<account>")
    add.add_argument("--base-url")
    add.add_argument("--region")
    add.add_argument("--aws-profile")
    for name, text in (
        ("remove", "remove a profile (needs presence)"),
        ("set-key", "store a profile's key in the OS keychain (needs presence)"),
        ("test", "send one test post through a profile"),
    ):
        cmd = judge_sub.add_parser(name, parents=[common], help=text)
        cmd.add_argument("name")
    decider = judge_sub.add_parser("decider", help="the local decider")
    dec_sub = decider.add_subparsers(dest="decider_command", metavar="<command>", required=True)
    inst = dec_sub.add_parser("install", parents=[common], help="install (needs presence)")
    inst.add_argument("--model", default=DEFAULT_MODEL)
    for name in ("serve", "stop", "status"):
        dec_sub.add_parser(name, parents=[common], help=f"{name} the local decider")


def _run_params(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "run_id", None):
        return {"run_id": args.run_id}
    return {"workspace": os.path.realpath(os.getcwd())}


def cmd_box(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal box profile|run|ingest``."""
    from krewkal.cli.commands import EXIT_OK, call  # noqa: PLC0415

    params = {**_run_params(args), "tool": args.tool}
    if args.box_command == "profile":
        result = call(home, "box.profile", {**params, "print": bool(args.print)})
        if args.print and not out.as_json:
            for path, text in result["files"].items():
                out.result({}, f"==> {path}\n{text}")
            return EXIT_OK
        notes = "".join(f"\nnote: {n}" for n in result["notes"])
        out.result(result, f"Profile {result['profile']} ({result['profile_sha256']}){notes}")
        return EXIT_OK
    if args.box_command == "ingest":
        if args.records_path:
            params["records_path"] = os.path.realpath(args.records_path)
        result = call(home, "box.ingest", params)
        out.result(result, f"Ingested {result['ingested']} lines, {result['denies']} new denies.")
        return EXIT_OK
    extra = list(args.args)
    if extra[:1] == ["--"]:
        extra = extra[1:]
    launch = call(home, "box.run", {**params, "args": extra}, presence=True)
    for note in launch.get("notes", []):
        out.stderr.write(f"krewkal: note: {note}\n")
    env = {**os.environ, **launch["env"]}
    code = subprocess.call(launch["argv"], env=env, cwd=launch["cwd"])  # noqa: S603
    final = call(
        home, "box.ingest", {"run_id": launch["run_id"], "tool": launch["tool"], "final": True}
    )
    out.result(
        {"box_exit": code, "ingest": final},
        f"Box exited {code}. Box denials recorded as incidents: {final['denies']}.",
    )
    return code if 0 <= code < 256 else 1


def _profile(args: argparse.Namespace) -> dict[str, str]:
    profile = {"type": args.type, "model": args.model}
    for key in ("key_ref", "base_url", "region", "aws_profile"):
        value = getattr(args, key)
        if value:
            profile[key] = value
    return profile


def cmd_judge(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal judge list|add|remove|set-key|test|decider ...``."""
    from krewkal.cli.commands import EXIT_FAILED, EXIT_OK, EXIT_USAGE, call  # noqa: PLC0415

    sub = args.judge_command
    if sub == "list":
        result = call(home, "judge.status", {})
        rows = [f"{p['name']:<16} {p['type']:<18} {p['breaker']}" for p in result["profiles"]]
        state = "on" if result["enabled"] else "off (config not confirmed)"
        out.result(result, "\n".join([f"Judges: {state}", *rows]) if rows else "No profiles.")
        return EXIT_OK
    if sub == "add":
        result = call(
            home, "judge.add", {"name": args.name, "profile": _profile(args)}, presence=True
        )
        out.result(result, f"Added {result['name']} ({result['config_sha256']}).")
        return EXIT_OK
    if sub == "remove":
        result = call(home, "judge.remove", {"name": args.name}, presence=True)
        out.result(result, f"Removed {result['name']}.")
        return EXIT_OK
    if sub == "set-key":
        key = (
            getpass.getpass(f"Key for {args.name} (not shown): ")
            if sys.stdin.isatty()
            else sys.stdin.readline().strip()
        )
        result = call(home, "judge.set_key", {"name": args.name, "key": key}, presence=True)
        out.result(result, f"Stored the key for {result['name']} in the OS keychain.")
        return EXIT_OK
    if sub == "test":
        result = call(home, "judge.test", {"name": args.name})
        text = (
            f"ok in {result['latency_ms']} ms" if result["ok"] else f"error: {result.get('error')}"
        )
        out.result(result, f"{args.name}: {text}")
        return EXIT_OK if result["ok"] else EXIT_FAILED
    return _cmd_decider(args, home, out, call, EXIT_OK, EXIT_FAILED, EXIT_USAGE)


def _cmd_decider(  # noqa: PLR0913, PLR0917 - exit codes passed to avoid an import cycle
    args: argparse.Namespace,
    home: KrewkalHome,
    out: Out,
    call: Any,
    ok: int,
    failed: int,
    usage: int,
) -> int:
    sub = args.decider_command
    if sub == "install":
        out.stderr.write(LICENCE_NOTICE.format(model=args.model) + "\n> ")
        out.stderr.flush()
        if sys.stdin.readline().strip() != "accept":
            out.error("licence_not_accepted", "Install cancelled: the licence was not accepted.")
            return usage
        status = call(
            home,
            "judge.decider_install",
            {"model": args.model, "licence_accepted": True},
            presence=True,
        )
        last = ""
        while status.get("install", status).get("state") == "installing":
            step = status.get("install", status).get("step", "")
            if step != last:
                out.stderr.write(f"krewkal: {step}\n")
                last = step
            time.sleep(INSTALL_POLL_S)
            status = call(home, "judge.decider_status", {})
        final = status.get("install", status)
        out.result(final, f"Decider install: {final.get('state')} {final.get('error', '')}".strip())
        return ok if final.get("state") == "installed" else failed
    method = {"serve": "judge.decider_serve", "stop": "judge.decider_stop"}.get(
        sub, "judge.decider_status"
    )
    result = call(home, method, {}, presence=sub == "serve")  # serving can take two minutes
    out.result(result, f"Decider: {result.get('state')} {result.get('error', '')}".strip())
    return failed if result.get("state") == "error" else ok
