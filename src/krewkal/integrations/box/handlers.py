"""Local API handlers ``box.profile``, ``box.run`` and ``box.ingest`` (local-api.md section 3).

- ``box.profile`` generates and writes the profile for a run and a tool. No presence: it
  changes nothing outside KrewKal's own folders.
- ``box.run`` (presence) checks the platform, the ``box`` binary and telemetry, writes the
  profile, records ``tool.connected`` with the profile hash, starts a live tail of the Box
  home's ``runs/<profile>-*/records.jsonl`` and returns the launch spec the CLI runs.
- ``box.ingest`` reads what is new in those files (or one named file inside the Box home),
  writes the records, and with ``final: true`` stops the live tail.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import krewkal
from krewkal.board.run import Run, RunState
from krewkal.board.run_limits import LimitsError, resolve_limits
from krewkal.core.errors import ApiError
from krewkal.core.seams import DAEMON, Actor
from krewkal.integrations.box.ingest import BoxIngestor, IngestResult, IngestState
from krewkal.integrations.box.profile import (
    TOOL_PACKS,
    PathRule,
    ProfileError,
    ProfileInputs,
    ShimLaunch,
    generate_profile,
    profile_name,
    write_profile,
)
from krewkal.integrations.box.runner import (
    BoxRefusalError,
    Launch,
    Runner,
    box_home_for,
    check_platform,
    check_telemetry,
    check_version,
    child_env,
    default_runner,
    find_box,
    prepare_box_home,
)

if TYPE_CHECKING:
    from krewkal.core.daemon import Context, Daemon

log = logging.getLogger("krewkal.box")

TAIL_INTERVAL_S = 0.5
BLOCKING_ACTIONS = frozenset({"deny", "confirm", "guide", "pause", "kill"})
#: User-config key per KrewKal tool name.
CONFIG_TOOL = {"claude_code": "claude_code", "codex": "codex", "kiro_cli": "kiro_cli"}
TOOL_ALIASES = {"claude": "claude_code", "kiro": "kiro_cli", "codex": "codex"}


def shim_launch() -> ShimLaunch:
    """The interpreter and package folder of this KrewKal install."""
    package_root = Path(krewkal.__file__).resolve().parent.parent
    return ShimLaunch(
        python=os.path.realpath(sys.executable),
        python_root=os.path.realpath(sys.base_prefix),
        package_root=str(package_root),
    )


class BoxService:
    """Per-daemon state: the live tails and the platform hooks tests replace."""

    def __init__(
        self,
        runner: Runner = default_runner,
        *,
        check_host: bool = True,
        box_home: Path | None = None,
    ) -> None:
        self.runner = runner
        self.check_host = check_host
        self.box_home = box_home
        self.shim = shim_launch()
        self._tails: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        """Daemon shutdown: stop every live tail."""
        self.stop_all()

    def stop_all(self) -> None:
        """Stop every live tail (daemon shutdown)."""
        with self._lock:
            for event in self._tails.values():
                event.set()
            self._tails.clear()


def box_home(daemon: Daemon) -> Path:
    """The Box home for this daemon (a test or live harness may set another)."""
    return service(daemon).box_home or box_home_for(daemon.home)


def service(daemon: Daemon) -> BoxService:
    """The daemon's box service, created on first use."""
    existing = daemon.integrations.get("box")
    if isinstance(existing, BoxService):
        return existing
    created = BoxService()
    daemon.integrations["box"] = created
    return created


def _tool(params: Mapping[str, Any]) -> str:
    raw = params.get("tool")
    tool = TOOL_ALIASES.get(str(raw), str(raw))
    if tool not in TOOL_PACKS:
        raise ApiError(
            "box_no_pack",
            "Box ships packs for Claude Code, Codex and Kiro CLI only (no Cursor pack).",
            tool=str(raw)[:32],
        )
    return tool


def _run(daemon: Daemon, params: Mapping[str, Any]) -> Run:
    run_id = params.get("run_id")
    if isinstance(run_id, str) and run_id:
        return daemon.runs.get(run_id)
    workspace = params.get("workspace")
    if isinstance(workspace, str) and workspace.startswith("/"):
        return daemon.runs.run_for_workspace(workspace)
    raise ApiError("invalid_params", "run_id or an absolute workspace is required")


def _box_config(
    daemon: Daemon, tool: str
) -> tuple[str | None, tuple[tuple[str, str], ...], str | None]:
    data = daemon.config.data if daemon.config is not None else {}
    box = data.get("box") or {}
    key = CONFIG_TOOL[tool]
    pack = (box.get("provider_packs") or {}).get(key)
    options = tuple(sorted(((box.get("options") or {}).get(key) or {}).items()))
    aws_profile = box.get("aws_profile")
    return (
        pack if isinstance(pack, str) else None,
        tuple((str(k), str(v)) for k, v in options),
        aws_profile if isinstance(aws_profile, str) else None,
    )


def _path_rules(doc: Mapping[str, Any]) -> tuple[PathRule, ...]:
    rules = []
    for rule in doc.get("rules") or []:
        if (
            isinstance(rule, Mapping)
            and rule.get("kind") == "path"
            and rule.get("mode") == "enforce"
            and rule.get("action") in BLOCKING_ACTIONS
        ):
            match = rule.get("match") or {}
            rules.append(
                PathRule(
                    rule_id=str(rule["id"]),
                    globs=tuple(str(g) for g in match.get("globs") or ()),
                    ops=tuple(str(o) for o in match.get("ops") or ()),
                    description=str(rule.get("description") or rule.get("message") or ""),
                )
            )
    return tuple(rules)


def profile_inputs(daemon: Daemon, run: Run, tool: str) -> ProfileInputs:
    """Inputs for a run: its task and approved policy, re-read and checked against the run."""
    policy = daemon.store.approved_policy(run.workspace_root_sha256)
    if policy is None or policy.sha256 != run.policy_sha256:
        raise ApiError(
            "policy_unapproved",
            "the approved policy changed since this run started; start a new run",
        )
    task = daemon.runs.task_loader.load(run.workspace_root, run.task.path)
    if task.sha256 != run.task.sha256:
        raise ApiError("task_invalid", "the task file changed since this run started")
    try:
        limits = resolve_limits(policy.doc, task.front_matter)
    except LimitsError as exc:
        raise ApiError(
            "task_invalid", "the task no longer fits the policy", problems=exc.problems
        ) from exc
    pack, options, aws_profile = _box_config(daemon, tool)
    svc = service(daemon)
    return ProfileInputs(
        run_id=run.run_id,
        tool=tool,
        workspace_root=os.path.realpath(run.workspace_root),
        user_home=os.path.realpath(daemon.hook_state.user_home),
        krewkal_home=os.path.realpath(daemon.home.root),
        box_home=os.path.realpath(box_home(daemon)),
        shim=svc.shim,
        scope_write=limits.scope_write + limits.scope_scratch,
        egress=limits.egress,
        path_rules=_path_rules(policy.doc),
        provider_pack=pack,
        options=options,
        aws_profile=aws_profile,
    )


def _generate(daemon: Daemon, run: Run, tool: str) -> Any:
    try:
        generated = generate_profile(profile_inputs(daemon, run, tool))
    except ProfileError as exc:
        raise ApiError("invalid_params", f"cannot build a Box profile: {exc}") from exc
    return generated


def box_profile(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``box.profile``: write (or with ``print``, only return) the generated profile."""
    tool = _tool(params)
    run = _run(daemon, params)
    generated = _generate(daemon, run, tool)
    if not params.get("print"):
        write_profile(generated)
    out: dict[str, Any] = {
        "profile": generated.name,
        "profile_dir": generated.directory,
        "profile_sha256": generated.sha256,
        "notes": list(generated.notes),
    }
    if params.get("print"):
        out["files"] = {p: d.decode("ascii") for p, d in sorted(generated.files.items())}
    return out


def _refusal(exc: BoxRefusalError) -> ApiError:
    return ApiError(exc.code, exc.message)


def _records_files(box_home: Path, name: str) -> list[Path]:
    """Records files of every Box run of profile ``name``.

    Box shortens the profile name in run folder names (``kk-claude-7b7f3-<id>`` for
    ``kk-claude-7b7f3a6c``, observed on 0.1.11), so runs are matched by the ``profile-name``
    file Box writes in each run folder.
    """
    runs = box_home / "runs"
    if not runs.is_dir():
        return []
    found = []
    for run in sorted(runs.iterdir()):
        marker = run / "profile-name"
        try:
            if run.is_dir() and marker.read_text(encoding="utf-8").strip() == name:
                found.append(run / "records.jsonl")
        except OSError:
            continue
    return found


def _ingestor(daemon: Daemon, run: Run, tool: str | None) -> BoxIngestor:
    state = IngestState(daemon.home.root / "box" / "ingest" / f"{run.run_id}.json")
    return BoxIngestor(
        daemon.records,
        run_id=run.run_id,
        workspace_root=os.path.realpath(run.workspace_root),
        user_home=os.path.realpath(daemon.hook_state.user_home),
        tool=tool,
        state=state,
    )


_INGEST_LOCK = threading.Lock()


def ingest_run(
    daemon: Daemon, run: Run, tool: str, paths: list[Path] | None = None
) -> IngestResult:
    """Ingest everything new for a run and tool; returns the combined result."""
    home_dir = box_home(daemon)
    name = profile_name(run.run_id, tool)
    files = paths if paths is not None else _records_files(home_dir, name)
    total = IngestResult()
    with _INGEST_LOCK:
        ingestor = _ingestor(daemon, run, tool)
        for path in files:
            result = ingestor.ingest_file(path)
            total.denies += result.denies
            total.duplicates += result.duplicates
            total.permits.update(result.permits)
            total.malformed += result.malformed
            total.lines += result.lines
    return total


def _tail(daemon: Daemon, run_id: str, tool: str, stop: threading.Event) -> None:
    while not stop.wait(TAIL_INTERVAL_S):
        try:
            run = daemon.runs.get(run_id)
            ingest_run(daemon, run, tool)
            if run.terminal:
                ingest_run(daemon, run, tool)
                return
        except Exception:
            log.exception("box tail for %s failed", run_id)


def start_tail(daemon: Daemon, run: Run, tool: str) -> None:
    """Start (or keep) the live tail for a run and tool."""
    svc = service(daemon)
    key = f"{run.run_id}/{tool}"
    with svc._lock:
        if key in svc._tails:
            return
        stop = threading.Event()
        svc._tails[key] = stop
    thread = threading.Thread(
        target=_tail, args=(daemon, run.run_id, tool, stop), name=f"box-tail-{key}", daemon=True
    )
    thread.start()


def stop_tail(daemon: Daemon, run_id: str, tool: str) -> None:
    """Stop the live tail for a run and tool, if any."""
    svc = service(daemon)
    with svc._lock:
        stop = svc._tails.pop(f"{run_id}/{tool}", None)
    if stop is not None:
        stop.set()


def box_run(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``box.run``: checks, presence, profile, tail; returns the launch spec."""
    tool = _tool(params)
    run = _run(daemon, params)
    if run.state is not RunState.ACTIVE:
        raise ApiError("run_not_active", "the run is not active", state=run.state.value)
    args = params.get("args") or []
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args) or len(args) > 64:
        raise ApiError("invalid_params", "args must be a list of at most 64 strings")
    svc = service(daemon)
    home_dir = box_home(daemon)
    env = child_env(home_dir)
    user_home = daemon.hook_state.user_home
    try:
        if svc.check_host:
            check_platform()
        box = find_box(os.environ.get("PATH"), user_home)
        version = check_version(box, {**os.environ, **env}, svc.runner)
    except BoxRefusalError as exc:
        raise _refusal(exc) from exc
    generated = _generate(daemon, run, tool)
    # The [box] settings come from config.toml, which no daemon method writes yet: the
    # person sees them in the prompt before the run starts.
    pack, options, _aws = _box_config(daemon, tool)
    shown_options = ", ".join(f"{k}={v}" for k, v in options)
    daemon.runs.presence.require(
        action="box_run",
        target=run.run_id,
        summary=(
            f"Run {tool} in Strands Box {version} for run {run.run_id}, with profile "
            f"{generated.name} ({generated.sha256[:19]}) and Box telemetry off. "
            f"Provider pack: {pack or 'none'}; options: {shown_options or 'none'}."
        ),
        facts={
            "run_id": run.run_id,
            "tool": tool,
            "profile_sha256": generated.sha256,
            "provider_pack": pack,
            "options": dict(options),
        },
        client_kind=ctx.client_kind,
        peer_pid=ctx.peer.pid,
    )
    try:
        prepare_box_home(home_dir)
        write_profile(generated)
        telemetry = check_telemetry(box, {**os.environ, **env}, home_dir, svc.runner)
    except BoxRefusalError as exc:
        raise _refusal(exc) from exc
    daemon.records.append(
        "tool.connected",
        actor=Actor(kind="person", os_user=ctx.os_user[:64]).to_dict(),
        attrs={
            "krewkal.box.profile_sha256": generated.sha256,
            "krewkal.box.version": version,
            "krewkal.box.telemetry": telemetry,
        },
        run_id=run.run_id,
    )
    start_tail(daemon, run, tool)
    launch = Launch(
        argv=(box, "run", generated.name, "--no-banner", "--", *args),
        env=env,
        cwd=os.path.realpath(run.workspace_root),
        box_home=str(home_dir),
        profile=generated.name,
        profile_sha256=generated.sha256,
        notes=(
            *generated.notes,
            "Native agent file tools are not governed by Box's file rules and leave no "
            "record; incidents cover the box shell, Python and network only.",
        ),
    )
    return {**launch.to_json(), "run_id": run.run_id, "tool": tool, "telemetry": telemetry}


def box_ingest(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``box.ingest``: read new decisions; ``final`` stops the live tail."""
    tool = _tool(params)
    run = _run(daemon, params)
    paths: list[Path] | None = None
    records_path = params.get("records_path")
    if records_path is not None:
        if not isinstance(records_path, str) or not records_path.startswith("/"):
            raise ApiError("invalid_params", "records_path must be absolute")
        path = Path(os.path.realpath(records_path))
        box_runs = Path(os.path.realpath(box_home(daemon))) / "runs"
        if box_runs not in path.parents or path.name != "records.jsonl":
            raise ApiError(
                "invalid_params", "records_path must be a records.jsonl in KrewKal's Box home"
            )
        paths = [path]
    result = ingest_run(daemon, run, tool, paths)
    if params.get("final"):
        stop_tail(daemon, run.run_id, tool)
    return {**result.to_json(), "run_id": run.run_id}


def record_alert(daemon: Daemon, kind: str, run_id: str | None = None) -> None:
    """An alert the box path raises outside ingest."""
    daemon.records.append(
        "alert", actor=DAEMON.to_dict(), attrs={"error.type": kind}, run_id=run_id
    )


BOX_HANDLERS = {
    "box.profile": box_profile,
    "box.run": box_run,
    "box.ingest": box_ingest,
}
