"""The daemon side of the value surfaces (docs/contracts/surfaces.md).

The record sink calls :meth:`SurfaceWatcher.observe` after every record it writes. That
call only counts the record into the run's :class:`RunTally` and queues work; the
daemon's timer thread calls :meth:`SurfaceWatcher.tick`, which

- finishes the summary of every run that ended, was killed, passed its deadline or was
  paused at a cap, and writes one ``run.summarized`` record (counts only);
- hands action-needed records to the :class:`Notifier` (off unless turned on);
- rewrites ``$KREWKAL_HOME/surfaces/statusline.json`` when something changed.

``run.end`` and ``run.kill`` call :meth:`finish` directly, so the CLI can print the summary
in the terminal that ended the run.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from krewkal.board.run import LIVE, Run, RunState
from krewkal.core.paths import atomic_write, ensure_private_dir
from krewkal.core.seams import DAEMON
from krewkal.policy.approvals import APPROVAL_TTL
from krewkal.recorder.files import RecorderPaths, parse_line, read_lines
from krewkal.recorder.ids import format_ts, parse_ts
from krewkal.roi.usage import UsageLedger
from krewkal.surfaces.notify import Notifier, Sender, Settings, message_for, system_sender
from krewkal.surfaces.statusline import STATE_SCHEMA, state_path
from krewkal.surfaces.summary import (
    RunTally,
    needs_summary,
    summarized_attrs,
    summary_doc,
)

if TYPE_CHECKING:
    from krewkal.core.daemon import Daemon

log = logging.getLogger("krewkal.surfaces")

#: How long a finished run stays on the status line and in memory.
KEEP_FINISHED = timedelta(hours=12)
MIN_WRITE_INTERVAL_S = 0.25
RESOLVED = ("lesson.promoted", "lesson.rejected")
RESOLVED_BYTES = tuple(kind.encode("ascii") for kind in RESOLVED)


class SurfaceWatcher:
    """Per-daemon tallies, summaries, notifications and the status line state file."""

    def __init__(
        self,
        daemon: Daemon,
        *,
        sender: Sender | None = None,
        local_now: Callable[[], datetime] | None = None,
        background: bool = True,
    ) -> None:
        self.daemon = daemon
        self.tallies: dict[str, RunTally] = {}
        self.summaries: dict[str, dict[str, Any]] = {}
        self.resolved: set[str] = set()
        self.usage_ledger = UsageLedger()
        self.notifier = Notifier(sender=sender or system_sender, background=background)
        self._local_now = local_now or (lambda: datetime.now().astimezone())
        self._lock = threading.RLock()
        self._finish_queue: list[str] = []
        self._events: list[dict[str, Any]] = []
        self._dirty = True
        self._last_write = 0.0
        self._counter = 0

    # -- settings ----------------------------------------------------------------------

    def settings(self) -> Settings:
        """``[surfaces]`` from the user config; defaults when the file was hand-edited."""
        config = self.daemon.config
        if config is None or config.hand_edited:
            return Settings()
        return Settings.from_config(config.data)

    # -- input -------------------------------------------------------------------------

    def _complete(self, record: dict[str, Any]) -> dict[str, Any]:
        """Records from the in-memory sink (tests) lack ids and times; add stand-ins."""
        if "record_id" in record and "ts" in record:
            return record
        self._counter += 1
        return {
            "record_id": f"mem_{self._counter:08d}",
            "ts": format_ts(self.daemon.clock.now()),
            **record,
        }

    def _count(self, record: dict[str, Any]) -> str | None:
        """Count one record. Returns the run id to finish, if the record ends a run."""
        kind = record.get("type")
        attrs = record.get("attrs") if isinstance(record.get("attrs"), dict) else {}
        if kind in RESOLVED and isinstance(attrs, dict):
            lesson_id = attrs.get("krewkal.lesson.id")
            if isinstance(lesson_id, str):
                self.resolved.add(lesson_id)
                self._dirty = True
        prior = self.usage_ledger.observe(record)
        run_id = record.get("run_id")
        if not isinstance(run_id, str) or not run_id or kind == "run.summarized":
            return None
        tally = self.tallies.get(run_id)
        if tally is None:
            tally = self.tallies[run_id] = RunTally(run_id)
        if kind == "usage.recorded":
            tally.note_prior(record, prior)
        tally.add(record)
        self._dirty = True
        if kind == "run.state_changed" and needs_summary(tally.state, tally.reason):
            return run_id
        return None

    def observe(self, record: object) -> None:
        """Called by the record sink after each append. Never raises, never blocks long."""
        if not isinstance(record, dict):
            return
        try:
            with self._lock:
                full = self._complete(record)
                finish = self._count(full)
                if finish is not None:
                    self._finish_queue.append(finish)
                if message_for(full) is not None:
                    self._events.append(full)
        except Exception:
            log.exception("surfaces: could not count a record")

    def seed(self) -> None:
        """On daemon start: count the records of live runs from the chain on disk.

        Without this, a daemon restarted during a run would summarise only what happened
        after the restart. Lines are parsed without verifying the chain (verify is the
        reader's job); only lines of live runs and lesson approvals are parsed.
        """
        try:
            with self.daemon.store.lock:
                live = {r.run_id for r in self.daemon.store.runs_in_states(LIVE)}
            lines = read_lines(RecorderPaths(self.daemon.home.root).records)
        except (OSError, AttributeError):
            return
        with self._lock:
            needles = [run_id.encode("ascii") for run_id in live]
            for line in lines:
                usage = b'"usage.recorded"' in line
                if (
                    not usage
                    and not any(n in line for n in needles)
                    and not any(kind in line for kind in RESOLVED_BYTES)
                ):
                    continue
                try:
                    record = parse_line(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get("run_id") in live or record.get("type") in RESOLVED:
                    self._count(record)
                elif record.get("type") == "usage.recorded":
                    # Usage outside the live runs only sets transcript baselines.
                    self.usage_ledger.observe(record)
            self._finish_queue.clear()

    # -- summaries ---------------------------------------------------------------------

    def finish(self, run_id: str) -> dict[str, Any] | None:
        """The run's summary, made once and recorded as ``run.summarized``.

        ``None`` when the daemon has no records of the run (for example it ended before
        this daemon started and no recorder was in use).
        """
        with self._lock:
            done = self.summaries.get(run_id)
            if done is not None:
                return done
            tally = self.tallies.get(run_id)
            if tally is None:
                return None
            doc = summary_doc(tally, self.resolved, now_ts=format_ts(self.daemon.clock.now()))
            self.summaries[run_id] = doc
            self._dirty = True
        try:
            self.daemon.records.append(
                "run.summarized",
                actor=DAEMON.to_dict(),
                attrs=summarized_attrs(doc),
                run_id=run_id,
            )
        except Exception:
            log.exception("surfaces: run.summarized not written")
        return doc

    # -- timer -------------------------------------------------------------------------

    def tick(self) -> None:
        """Finish ended runs, send notifications, write the status line state."""
        with self._lock:
            finish, self._finish_queue = self._finish_queue, []
            events, self._events = self._events, []
        for run_id in finish:
            self.finish(run_id)
        if events:
            self.notifier.settings = self.settings()
            now = self._local_now()
            for record in events:
                try:
                    self.notifier.handle(record, now)
                except Exception:
                    log.exception("surfaces: notification failed")
        self._prune()
        if self._dirty and time.monotonic() - self._last_write >= MIN_WRITE_INTERVAL_S:
            self.write_state()

    def _prune(self) -> None:
        cutoff = self.daemon.clock.now() - KEEP_FINISHED
        with self._lock:
            for run_id in list(self.summaries):
                ended = self.tallies[run_id].ended_at if run_id in self.tallies else None
                if ended is None or parse_ts(ended) < cutoff:
                    self.summaries.pop(run_id, None)
                    self.tallies.pop(run_id, None)
                    self._dirty = True

    # -- status line state -------------------------------------------------------------

    def _entry(self, run: Run, now: datetime, fallback: bool = False) -> dict[str, Any]:
        tally = self.tallies.get(run.run_id)
        entry: dict[str, Any] = {
            "run_id": run.run_id,
            "root_sha256": run.workspace_root_sha256,
            "state": run.state.value,
            "reason": run.state_reason.value,
            "changed_at": format_ts(run.state_changed_at),
            "posts": 0,
            "lessons_waiting": 0,
            "approvals_waiting": 0,
            "blocked": 0,
        }
        if fallback:
            # An automatic run that expired into the no_run fallback (ADR 0031b).
            entry["auto_fallback"] = True
        if tally is not None:
            entry["posts"] = tally.posts()
            entry["lessons_waiting"] = len(tally.lessons_waiting(self.resolved))
            entry["blocked"] = tally.blocked()
            if run.state.value == "active":
                entry["approvals_waiting"] = sum(
                    1
                    for ts in tally.approvals_open.values()
                    if ts and now - parse_ts(ts) < APPROVAL_TTL
                )
        return entry

    def state_doc(self, daemon_state: str = "running") -> dict[str, Any]:
        """The status line state: one entry per workspace, its live or latest run."""
        now = self.daemon.clock.now()
        with self._lock:
            known = list(self.tallies)
        # Lock order: the store lock is never taken while holding the watcher lock,
        # because records (and so observe) are written while the store lock is held.
        store = self.daemon.store
        with store.lock:
            runs = {r.run_id: r for r in store.runs_in_states(LIVE)}
            for run_id in known:
                if run_id not in runs:
                    found = store.get_run(run_id)
                    if found is not None:
                        runs[run_id] = found
            fallback = {
                run_id
                for run_id, run in runs.items()
                if run.state is RunState.EXPIRED and self.daemon.runs.auto_fallback(run)
            }
        with self._lock:
            best: dict[str, Run] = {}
            for run in runs.values():
                if not run.terminal or now - run.state_changed_at < KEEP_FINISHED:
                    old = best.get(run.workspace_root_sha256)
                    rank = (not run.terminal, run.state_changed_at)
                    if old is None or rank > (not old.terminal, old.state_changed_at):
                        best[run.workspace_root_sha256] = run
            entries = [self._entry(r, now, r.run_id in fallback) for r in best.values()]
        return {
            "schema": STATE_SCHEMA,
            "updated_at": format_ts(now),
            "daemon": daemon_state,
            "pid": os.getpid(),
            "runs": sorted(entries, key=lambda e: str(e["run_id"])),
        }

    def write_state(self, daemon_state: str = "running") -> None:
        """Rewrite the state file (0600 in a 0700 directory)."""
        try:
            doc = self.state_doc(daemon_state)
            path = state_path(self.daemon.home.root)
            ensure_private_dir(path.parent)
            atomic_write(path, json.dumps(doc, sort_keys=True, ensure_ascii=True) + "\n")
        except Exception:
            log.exception("surfaces: status line state not written")
            return
        with self._lock:
            self._dirty = False
            self._last_write = time.monotonic()

    def stop(self) -> None:
        """Daemon shutdown: say so in the state file, so the status line does not lie."""
        self.write_state("stopped")


__all__ = ["SurfaceWatcher"]
