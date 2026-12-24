"""``krewkald``: the local daemon and its two Unix sockets (local-api.md, ADR 0003, ADR 0006).

Sockets (threat model X5):

- **Decision socket** ``run/krewkald.sock`` serves the hook shim, the MCP server and the
  SDK (client kinds ``shim``, ``mcp``, ``sdk``): decisions, registration, posts, reads,
  status, pause and kill. A Box profile allows only this socket.
- **Admin socket** ``run/krewkald-admin.sock`` serves the CLI and the console (client
  kinds ``cli``, ``console``): start, resume, approvals, policy, keys and everything else
  in local-api.md section 3 that those kinds may call.

A method is served on a socket only when the method's "Who" column lists a client kind
that belongs to that socket, and the declared ``client.kind`` must belong to the socket
it arrived on. Both sockets are mode 0600 in the 0700 ``run/`` directory, and every
connection passes a peer-uid check before a byte is read.

Framing: JSON-RPC 2.0, one UTF-8 JSON object per line, at most 1 MiB per message.

Handlers: the daemon, run and agent methods are here; every other track keeps its own
map (hooks, approvals and policy in :mod:`krewkal.core.handlers`, connectors, board, Box
and judges in their packages). :mod:`krewkal.core.registry` is the one place that lists
and merges them, refusing duplicates. Tests may add more with :meth:`Daemon.register`. Until then a
listed method fails with ``method_not_found`` and ``planned: true``; callers on policy
paths treat any error as deny.

Records: :func:`main` opens the flight recorder (:mod:`krewkal.core.recorder_sink`), so
every run event, decision, presence check and admin action is appended to the signed
hash chain. Tests may pass an in-memory sink instead.

Presence: :func:`main` connects the platform mechanism (macOS LocalAuthentication helper
or Linux polkit) through :class:`~krewkal.core.presence.service.SeamChecker`, which also
honours the guarded test mode (:mod:`krewkal.core.presence.testmode`).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import logging
import os
import pwd
import signal
import socket
import socketserver
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from krewkal.core import governed
from krewkal.core.clock import Clock, SystemClock
from krewkal.core.config import LoadedConfig, load_config
from krewkal.core.errors import ApiError, ConfigError, KrewkalError
from krewkal.core.handlers import HookState, run_ended
from krewkal.core.keychain import DEFAULT_SERVICE, SecretBackend, open_keychain
from krewkal.core.paths import KrewkalHome, check_private
from krewkal.core.peercred import PeerCred, peer_credentials
from krewkal.core.presence_gate import PresenceGate
from krewkal.core.recorder_sink import RecorderSink, open_recorder
from krewkal.core.registry import CONTEXT_PROVIDERS, build_handlers
from krewkal.core.runs import Caller, RunManager
from krewkal.core.seams import (
    DAEMON,
    Actor,
    MemoryRecordSink,
    PresenceChecker,
    PresenceResult,
    RecordSink,
    TaskLoader,
    UnavailablePresence,
)
from krewkal.core.store import Store, open_store
from krewkal.core.task_loader import DefaultTaskLoader
from krewkal.judge.envguard import refused_variables
from krewkal.policy.approvals import ApprovalStore
from krewkal.roi.handlers import ROI_METHODS
from krewkal.surfaces.handlers import SURFACE_METHODS
from krewkal.surfaces.watcher import SurfaceWatcher

log = logging.getLogger("krewkald")

MAX_MESSAGE = 1 << 20
IDLE_TIMEOUT_S = 600.0
TICK_S = 0.5
META_CONFIG_SHA = "config_sha256"

SocketName = Literal["decision", "admin"]
DECISION_KINDS = frozenset({"shim", "mcp", "sdk"})
ADMIN_KINDS = frozenset({"cli", "console"})
ALL_KINDS = DECISION_KINDS | ADMIN_KINDS
SOCKET_KINDS: Mapping[SocketName, frozenset[str]] = {
    "decision": DECISION_KINDS,
    "admin": ADMIN_KINDS,
}

TokenRule = Literal["no", "yes", "optional"]


@dataclass(frozen=True)
class MethodSpec:
    """One row of local-api.md section 3."""

    name: str
    who: frozenset[str]
    agent_auth: TokenRule = "no"

    def served_on(self, sock: SocketName) -> bool:
        """True when some allowed client kind belongs to ``sock``."""
        return bool(self.who & SOCKET_KINDS[sock])


def _spec(name: str, who: str, rule: TokenRule = "no") -> MethodSpec:
    kinds = ALL_KINDS if who == "all" else frozenset(who.split(","))
    return MethodSpec(name, kinds, rule)


_CLI = "cli"
_ADMIN = "cli,console"
_AGENT = "mcp,sdk"

#: Every method in local-api.md section 3, with its allowed client kinds and token rule.
METHODS: Mapping[str, MethodSpec] = {
    s.name: s
    for s in (
        _spec("daemon.health", "all"),
        _spec("hook.decide", "shim,sdk", "optional"),
        _spec("hook.context", "shim"),
        _spec("agent.register", _AGENT),
        _spec("agent.leave", _AGENT, "yes"),
        _spec("run.start", _ADMIN),
        _spec("run.status", "all", "optional"),
        _spec("run.pause", "cli,console,mcp,sdk", "optional"),
        _spec("run.kill", "cli,console,mcp,sdk", "optional"),
        _spec("run.resume", _ADMIN),
        _spec("run.end", _ADMIN),
        _spec("post.create", _AGENT, "yes"),
        _spec("inbox.read", _AGENT, "yes"),
        _spec("lesson.keep", _AGENT, "yes"),
        _spec("lesson.recall", _AGENT, "yes"),
        _spec("lesson.promote", _ADMIN),
        _spec("lesson.reject", _ADMIN),
        _spec("lesson.list", _ADMIN),
        _spec("board.read", _ADMIN),
        _spec("approval.list", _ADMIN),
        _spec("approval.grant", _ADMIN),
        _spec("approval.deny", _ADMIN),
        _spec("policy.status", "all", "optional"),
        _spec("policy.diff", _ADMIN),
        _spec("policy.apply", _ADMIN),
        _spec("alert.list", _ADMIN),
        _spec("recorder.verify", _ADMIN),
        _spec("recorder.export", _ADMIN),
        _spec("judge.status", _ADMIN),
        _spec("judge.add", _CLI),
        _spec("judge.remove", _CLI),
        _spec("judge.set_key", _CLI),
        _spec("judge.allowed_hosts", _CLI),
        _spec("judge.test", _CLI),
        _spec("judge.decider_install", _CLI),
        _spec("judge.decider_serve", _CLI),
        _spec("judge.decider_stop", _CLI),
        _spec("judge.decider_status", _CLI),
        _spec("connector.connect", _CLI),
        _spec("connector.disconnect", _CLI),
        _spec("doctor.fix", _CLI),
        _spec("uninstall", _CLI),
        _spec("box.profile", _CLI),
        _spec("box.run", _CLI),
        _spec("box.ingest", _CLI),
        _spec("recorder.init", _CLI),
        _spec("recorder.rotate_key", _CLI),
        _spec("recorder.anchor_set", _CLI),
        _spec("recorder.anchor_push", _ADMIN),
        _spec("recorder.anchor_status", _ADMIN),
        *(_spec(name, who) for name, who in ROI_METHODS),
        *(_spec(name, who) for name, who in SURFACE_METHODS),
    )
}


@dataclass(frozen=True)
class Context:
    """What a handler knows about the call."""

    socket: SocketName
    client_kind: str
    peer: PeerCred
    os_user: str
    token: str | None

    def caller(self) -> Caller:
        """The caller as the run manager needs it."""
        return Caller(
            client_kind=self.client_kind,
            peer_pid=self.peer.pid,
            os_user=self.os_user,
            uid=self.peer.uid,
        )


Handler = Callable[["Daemon", dict[str, Any], Context], Any]


def _os_user(uid: int) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _str_param(params: Mapping[str, Any], name: str, *, required: bool = True) -> str | None:
    value = params.get(name)
    if value is None:
        if required:
            raise ApiError("invalid_params", f"{name} is required", field=name)
        return None
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ApiError("invalid_params", f"{name} must be a non-empty string", field=name)
    return value


# -- handlers ---------------------------------------------------------------------------


def _h_health(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    runs = daemon.runs.live_runs()
    return {
        "status": "ok",
        "uptime_s": int(time.monotonic() - daemon.started_monotonic),
        "chain_head_seq": daemon.chain_head_seq(),
        "runs_active": sum(1 for r in runs if r.state.value == "active"),
    }


def _h_register(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    reg = daemon.runs.register(
        tool=str(_str_param(params, "tool")),
        session_id=str(_str_param(params, "session_id")),
        reported_agent_id=str(_str_param(params, "reported_agent_id")),
        cwd=str(_str_param(params, "cwd")),
        agent_type=_str_param(params, "agent_type", required=False),
        model=_str_param(params, "model", required=False),
        tool_version=_str_param(params, "tool_version", required=False),
        parent_agent_ref=_str_param(params, "parent_agent_ref", required=False),
    )
    return {
        "agent_ref": reg.agent_ref,
        "agent_token": reg.agent_token,
        "run_id": reg.run_id,
        "task_id": reg.task_id,
        **daemon.runs.run_scope(reg.run_id),
    }


def _h_leave(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """The caller's session is done: revoke its membership and tokens (run.md 5)."""
    if ctx.token is None:
        raise ApiError("token_invalid", "this method needs an agent token")
    run, member = daemon.runs.authenticate(ctx.token)
    daemon.runs.revoke_member(run.run_id, member.agent_ref)
    return {"agent_ref": member.agent_ref, "status": "revoked"}


def _h_start(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    via: Literal["cli", "console"] = "console" if ctx.client_kind == "console" else "cli"
    run = daemon.runs.start(
        str(_str_param(params, "workspace")),
        str(_str_param(params, "task_path")),
        via=via,
        caller=ctx.caller(),
    )
    return run.to_dict()


def _target_run(daemon: Daemon, params: dict[str, Any], ctx: Context) -> str:
    """The run a call is about. With a token, only the token's own run."""
    run_id = _str_param(params, "run_id", required=False)
    if ctx.token is not None:
        own, _member = daemon.runs.authenticate(ctx.token)
        if run_id is not None and run_id != own.run_id:
            raise ApiError("not_permitted", "the token belongs to another run")
        return own.run_id
    if run_id is None:
        workspace = _str_param(params, "workspace", required=False)
        if workspace is None:
            raise ApiError("invalid_params", "run_id or workspace is required")
        return daemon.runs.run_for_workspace(workspace).run_id
    return run_id


def _actor(daemon: Daemon, ctx: Context) -> Actor:
    if ctx.token is not None:
        _run, member = daemon.runs.authenticate(ctx.token)
        return Actor(kind="agent", agent_ref=member.agent_ref, tool=member.tool)
    if ctx.client_kind in ADMIN_KINDS:
        return Actor(kind="person", os_user=ctx.os_user[:64])
    return DAEMON


def _h_status(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    return daemon.runs.get(_target_run(daemon, params, ctx)).to_dict()


def _h_pause(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    run_id = _target_run(daemon, params, ctx)
    return daemon.runs.pause(run_id, _actor(daemon, ctx)).to_dict()


def _summary(daemon: Daemon, run_id: str) -> dict[str, Any] | None:
    """The end-of-run summary (surfaces.md section 2); never fails the call."""
    if daemon.surfaces is None:
        return None
    try:
        return daemon.surfaces.finish(run_id)
    except Exception:
        log.exception("run summary failed")
        return None


def _h_kill(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    run_id = _target_run(daemon, params, ctx)
    out = daemon.runs.kill(run_id, _actor(daemon, ctx)).to_dict()
    out["summary"] = _summary(daemon, run_id)
    return out


def _h_resume(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    run_id = str(_str_param(params, "run_id"))
    return daemon.runs.resume(run_id, ctx.caller()).to_dict()


def _h_end(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    run_id = str(_str_param(params, "run_id"))
    run = daemon.runs.end(run_id, _actor(daemon, ctx), ctx.caller())
    out = run.to_dict()
    out["acceptance_check"] = run_ended(daemon, run)
    out["summary"] = _summary(daemon, run_id)
    return out


CORE_HANDLERS: Mapping[str, Handler] = {
    "daemon.health": _h_health,
    "agent.register": _h_register,
    "agent.leave": _h_leave,
    "run.start": _h_start,
    "run.status": _h_status,
    "run.pause": _h_pause,
    "run.kill": _h_kill,
    "run.resume": _h_resume,
    "run.end": _h_end,
}


# -- framing and dispatch --------------------------------------------------------------


def _response(req_id: Any, *, result: Any = None, error: ApiError | None = None) -> bytes:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id}
    if error is not None:
        body["error"] = error.to_jsonrpc()
    else:
        body["result"] = result
    return json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, path: Path, owner: Daemon, name: SocketName) -> None:
        self.owner = owner
        self.socket_name: SocketName = name
        # Create the socket node with mode 0600 from the start: no window where another
        # process could connect through a looser mode.
        old_umask = os.umask(0o177)
        try:
            super().__init__(str(path), _Connection)
        finally:
            os.umask(old_umask)
        os.chmod(path, 0o600)


class _Connection(socketserver.StreamRequestHandler):
    server: _Server

    def handle(self) -> None:
        owner = self.server.owner
        sock: socket.socket = self.request
        try:
            peer = peer_credentials(sock)
        except OSError:
            return
        if not owner.peer_allowed(peer):
            log.warning("closed a connection from uid %s", peer.uid)
            return
        sock.settimeout(IDLE_TIMEOUT_S)
        os_user = _os_user(peer.uid)
        while True:
            try:
                line = self.rfile.readline(MAX_MESSAGE + 1)
            except (TimeoutError, OSError):
                return
            if not line:
                return
            if len(line) > MAX_MESSAGE and not line.endswith(b"\n"):
                self._send(_response(None, error=ApiError("too_large", "message over 1 MiB")))
                return
            reply = owner.handle_line(line, self.server.socket_name, peer, os_user)
            if not self._send(reply):
                return

    def _send(self, data: bytes) -> bool:
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except OSError:
            return False
        return True


class Daemon:
    """One daemon for one KrewKal home."""

    def __init__(  # noqa: PLR0913 - wiring, each with a safe default
        self,
        home: KrewkalHome,
        *,
        presence: PresenceChecker | None = None,
        records: RecordSink | None = None,
        clock: Clock | None = None,
        task_loader: TaskLoader | None = None,
        secret_backend: SecretBackend | None = None,
        allow_file_keys: bool = False,
        keychain_service: str | None = None,
        warn: Callable[[str], None] | None = None,
        use_recorder: bool = False,
        user_home: str | None = None,
    ) -> None:
        self.home = home
        self.clock = clock or SystemClock()
        if use_recorder and records is not None:
            raise ValueError("pass either records or use_recorder, not both")
        self.records: RecordSink = records if records is not None else MemoryRecordSink()
        self._use_recorder = use_recorder
        self._recorder: RecorderSink | None = None
        self.hook_state = HookState(
            approvals=ApprovalStore(),
            user_home=user_home or os.path.expanduser("~"),
            context_providers=CONTEXT_PROVIDERS,
        )
        self._presence_checker = presence or UnavailablePresence()
        self._task_loader = task_loader or DefaultTaskLoader()
        self._secret_backend = secret_backend
        self._allow_file_keys = allow_file_keys
        self._keychain_service = keychain_service
        self._warn = warn or (lambda text: log.warning("%s", text))
        self.uid = os.getuid()
        self.handlers: dict[str, Handler] = build_handlers(CORE_HANDLERS, METHODS)
        #: State that integrations (Box tails, judges, the decider) keep in the daemon.
        self.integrations: dict[str, Any] = {}
        self.started_monotonic = time.monotonic()
        self.config: LoadedConfig | None = None
        self._servers: list[_Server] = []
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._closed = False
        self._pid_fd: int | None = None
        self.store: Store
        self.runs: RunManager
        #: Run summaries, notifications and the status line state (krewkal.surfaces).
        self.surfaces: SurfaceWatcher | None = None

    # -- extension ---------------------------------------------------------------------

    def register(self, method: str, handler: Handler) -> None:
        """Serve ``method`` (it must be listed in :data:`METHODS`) with ``handler``."""
        if method not in METHODS:
            raise ValueError(f"{method} is not a local API method")
        self.handlers[method] = handler

    def chain_head_seq(self) -> int | None:
        """The recorder's chain head, when the recorder exposes one."""
        head = getattr(self.records, "head_seq", None)
        value = head() if callable(head) else head
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def peer_allowed(self, peer: PeerCred) -> bool:
        """local-api.md section 1: only the daemon's own uid may talk to it."""
        return peer.uid == self.uid

    # -- lifecycle ---------------------------------------------------------------------

    def _lock_pid_file(self) -> None:
        fd = os.open(self.home.pid_file, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise KrewkalError("another krewkald is already running for this home") from exc
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        self._pid_fd = fd

    def _load_config(self) -> None:
        try:
            self.config = load_config(self.home.config, self.store.meta_get(META_CONFIG_SHA))
        except ConfigError as exc:
            self._warn(f"config.toml ignored, judges off: {exc}")
            self.config = None
            self._alert("config_invalid")
            return
        if self.config.hand_edited:
            self._warn(self.config.notes[0])
            self._alert("config_hand_edited")

    def _check_judge_env(self) -> None:
        """judge.md section 3: KREWKAL_* judge settings in the environment are refused."""
        refused = refused_variables(os.environ)
        if refused:
            self._warn("ignored judge settings in the environment: " + ", ".join(refused))
            self._alert("judge_env_refused")

    def _alert(self, kind: str) -> None:
        with contextlib.suppress(Exception):
            self.records.append("alert", actor=DAEMON.to_dict(), attrs={"error.type": kind})

    def start(self) -> None:
        """Check the home, open the store, bind both sockets and start serving."""
        self.home.ensure()
        check_private(self.home.root, self.uid)
        check_private(self.home.run_dir, self.uid)
        self._lock_pid_file()
        try:
            keychain = open_keychain(
                self.home,
                allow_file_fallback=self._allow_file_keys,
                backend=self._secret_backend,
                warn=self._warn,
                service=self._keychain_service or DEFAULT_SERVICE,
            )
            self.store = open_store(self.home.store_db, keychain)
            # Governed-workspace markers for the hook shim (ADR 0031a): one per applied
            # policy, so the shim can tell governed folders apart while the daemon is down.
            governed.sync(str(self.home.root), self.store.approved_roots())
            if self._use_recorder:
                self._recorder = RecorderSink(open_recorder(self.home, keychain, pid=os.getpid()))
                self.records = self._recorder
                for note in self._recorder.recorder.warnings:
                    self._warn(f"WARNING: {note}")
            gate = PresenceGate(
                self._presence_checker, self.records, self.clock, lambda: _os_user(self.uid)
            )
            self.runs = RunManager(
                home=self.home,
                store=self.store,
                clock=self.clock,
                records=self.records,
                presence=gate,
                task_loader=self._task_loader,
                on_record_error=lambda t, e: log.error("record %s failed: %s", t, e),
            )
            # Runs the daemon ends itself (automatic runs gone idle, ADR 0030) or that a
            # person's start replaces get the end-of-run check that run.end gives; their
            # summary comes from the surfaces watcher like any run the daemon ends.
            self.runs.on_finished = lambda run: run_ended(self, run)
            if self._recorder is None:  # the recorder writes its own daemon.started
                self.records.append(
                    "daemon.started",
                    actor=DAEMON.to_dict(),
                    attrs={"krewkal.daemon.pid": os.getpid()},
                )
            self._load_config()
            self._check_judge_env()
            self._start_surfaces()
            self.runs.check_heartbeat_gap()
            self.runs.tick()
            for name, path in (
                ("decision", self.home.decision_socket),
                ("admin", self.home.admin_socket),
            ):
                path.unlink(missing_ok=True)
                self._servers.append(_Server(path, self, name))  # type: ignore[arg-type]
        except BaseException:
            self._close()
            raise
        for server in self._servers:
            thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.2},
                name=f"krewkald-{server.socket_name}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)
        timer = threading.Thread(target=self._timer, name="krewkald-timer", daemon=True)
        timer.start()
        self._threads.append(timer)

    def _start_surfaces(self) -> None:
        """Count records for run summaries, notifications and the status line."""
        watcher = SurfaceWatcher(self)
        if self._use_recorder:
            watcher.seed()
        # Both built-in sinks call ``observer`` after each append (seams.py).
        setattr(self.records, "observer", watcher.observe)  # noqa: B010
        self.surfaces = watcher
        watcher.write_state()

    def _timer(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                runs = self.runs.tick()
                if self._recorder is not None:
                    active = any(r.state.value == "active" for r in runs)
                    self._recorder.tick(run_active=active)
            except Exception:
                log.exception("timer tick failed")
            if self.surfaces is not None:
                try:
                    self.surfaces.tick()
                except Exception:
                    log.exception("surfaces tick failed")

    def request_stop(self) -> None:
        """Ask :meth:`wait` to return. Safe to call from a signal handler."""
        self._stop.set()

    def wait(self) -> None:
        """Block until :meth:`request_stop` or :meth:`stop` is called."""
        self._stop.wait()

    def stop(self) -> None:
        """Stop serving, write ``daemon.stopped`` and close the store."""
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        for server in self._servers:
            server.shutdown()
        for integration in list(self.integrations.values()):
            closer = getattr(integration, "close", None)
            if callable(closer):
                with contextlib.suppress(Exception):
                    closer()
        if self._recorder is None:  # the recorder writes daemon.stopped when it closes
            with contextlib.suppress(Exception):
                self.records.append("daemon.stopped", actor=DAEMON.to_dict(), attrs={})
        if self.surfaces is not None:
            with contextlib.suppress(Exception):
                self.surfaces.tick()
                self.surfaces.stop()
        self._close()

    def _close(self) -> None:
        for server in self._servers:
            server.server_close()
            with contextlib.suppress(OSError):
                Path(server.server_address).unlink()  # type: ignore[arg-type]
        self._servers = []
        if self._recorder is not None:
            try:
                self._recorder.close()
            except Exception:
                log.exception("closing the recorder failed")
        store = getattr(self, "store", None)
        if store is not None:
            store.close()
        if self._pid_fd is not None:
            os.close(self._pid_fd)
            self._pid_fd = None

    # -- requests ----------------------------------------------------------------------

    def handle_line(self, line: bytes, sock: SocketName, peer: PeerCred, os_user: str) -> bytes:
        """Parse one request line and return one response line."""
        try:
            request = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _response(None, error=ApiError("parse_error", "not valid JSON"))
        req_id = request.get("id") if isinstance(request, dict) else None
        if not isinstance(req_id, str | int) or isinstance(req_id, bool):
            req_id = None
        try:
            result = self.dispatch(request, sock, peer, os_user)
        except ApiError as exc:
            return _response(req_id, error=exc)
        except Exception:
            log.exception("internal error")
            return _response(req_id, error=ApiError("internal", "internal daemon error"))
        return _response(req_id, result=result)

    def dispatch(self, request: Any, sock: SocketName, peer: PeerCred, os_user: str) -> Any:
        """Validate a parsed request, check permissions, and call its handler."""
        if (
            not isinstance(request, dict)
            or request.get("jsonrpc") != "2.0"
            or not isinstance(request.get("method"), str)
            or "id" not in request
            or not isinstance(request["id"], str | int)
            or isinstance(request["id"], bool)
        ):
            raise ApiError("invalid_request", "not a JSON-RPC 2.0 request")
        method = request["method"]
        params = request.get("params", {})
        if not isinstance(params, dict):
            raise ApiError("invalid_params", "params must be an object")
        spec = METHODS.get(method)
        if spec is None:
            raise ApiError("method_not_found", "unknown method", method=method[:64])
        client = params.get("client")
        if not isinstance(client, dict) or client.get("kind") not in ALL_KINDS:
            raise ApiError("invalid_params", "params.client.kind is required", field="client")
        kind = str(client["kind"])
        if kind not in SOCKET_KINDS[sock] or not spec.served_on(sock):
            raise ApiError(
                "not_permitted",
                f"{method} is not served to {kind} clients on the {sock} socket",
                socket=sock,
            )
        if kind not in spec.who:
            raise ApiError("not_permitted", f"{method} is not open to {kind} clients")
        token = params.get("agent_token")
        if token is not None and not isinstance(token, str):
            raise ApiError("token_invalid", "bad agent token")
        if spec.agent_auth == "yes" and token is None:
            raise ApiError("token_invalid", "this method needs an agent token")
        if spec.agent_auth == "no":
            token = None
        handler = self.handlers.get(method)
        if handler is None:
            raise ApiError("method_not_found", "not available in this build", planned=True)
        ctx = Context(socket=sock, client_kind=kind, peer=peer, os_user=os_user, token=token)
        return handler(self, params, ctx)


# -- entry point ------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Arguments of ``krewkald``."""
    parser = argparse.ArgumentParser(
        prog="krewkald", description="KrewKal local daemon. Runs in the foreground."
    )
    parser.add_argument("--home", help="KrewKal home (default $KREWKAL_HOME, else ~/.krewkal)")
    parser.add_argument(
        "--foreground", action="store_true", help="accepted for service managers; always on"
    )
    parser.add_argument(
        "--insecure-file-keys",
        action="store_true",
        help="keep keys in 0600 files when no OS keychain exists (weaker; prints a warning)",
    )
    return parser


def platform_presence(home: KrewkalHome) -> PresenceChecker:
    """The presence mechanism for this machine, behind core's seam.

    In the guarded test mode no platform mechanism is prepared. Otherwise, on macOS the
    helper is built with ``swiftc`` when it is missing (a build failure leaves presence
    unavailable, so gated actions fail with ``presence_required``).
    """
    from krewkal.core.presence.service import SeamChecker, platform_provider  # noqa: PLC0415
    from krewkal.core.presence.testmode import scripted_result  # noqa: PLC0415

    if scripted_result(home.root) is not None:
        return SeamChecker(home.root, provider=None, result_type=PresenceResult)
    if sys.platform == "darwin":
        from krewkal.core.presence.macos_auth import (  # noqa: PLC0415
            HELPER_NAME,
            BuildError,
            ensure_helper,
        )

        (home.root / "bin").mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            ensure_helper(home.root / "bin" / HELPER_NAME)
        except (BuildError, OSError) as exc:
            log.warning("presence helper not built: %s", exc)
    return SeamChecker(home.root, provider=platform_provider(home.root), result_type=PresenceResult)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the daemon until SIGTERM or SIGINT. Returns a process exit code."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="krewkald: %(levelname)s %(message)s")
    home = KrewkalHome.resolve(args.home)
    home.ensure()
    daemon = Daemon(
        home,
        presence=platform_presence(home),
        allow_file_keys=args.insecure_file_keys,
        warn=lambda text: print(text, file=sys.stderr, flush=True),
        use_recorder=True,
    )
    try:
        daemon.start()
    except KrewkalError as exc:
        print(f"krewkald: {exc}", file=sys.stderr)
        return 1

    def _on_signal(_signum: int, _frame: object) -> None:
        daemon.request_stop()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    daemon.wait()
    daemon.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
