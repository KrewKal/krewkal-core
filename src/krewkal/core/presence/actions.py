"""The fixed list of actions that need a human-presence check (human-presence.md section 1).

The list lives in code. No policy, config or flag can remove an item from it.
"""

from __future__ import annotations

from enum import StrEnum


class Action(StrEnum):
    """An action that lowers protection or makes something last."""

    RUN_START = "run_start"
    RUN_RESUME = "run_resume"
    RUN_END_PAUSED = "run_end_paused"
    RUN_END = "run_end"
    APPROVE = "approve"
    LESSON_PROMOTE = "lesson_promote"
    POLICY_APPLY = "policy_apply"
    CONNECT = "connect"
    DISCONNECT = "disconnect"
    DOCTOR_FIX = "doctor_fix"
    UNINSTALL = "uninstall"
    JUDGE_CHANGE = "judge_change"
    DECIDER_INSTALL = "decider_install"
    BOX_RUN = "box_run"
    EXPORT_UNSCRUBBED = "export_unscrubbed"
    RECORDER_ROTATE_KEY = "recorder_rotate_key"
    RECORDER_ANCHOR_SET = "recorder_anchor_set"
    PRESENCE_CONFIG = "presence_config"
    SURFACES_CHANGE = "surfaces_change"
    INIT = "init"

    @property
    def polkit_id(self) -> str:
        """The polkit action id, for example ``dev.krewkal.presence.run-start``."""
        return "dev.krewkal.presence." + self.value.replace("_", "-")

    @property
    def label(self) -> str:
        """Short ASCII text for the OS prompt."""
        return _LABELS[self]


_LABELS: dict[Action, str] = {
    Action.RUN_START: "start a run",
    Action.RUN_RESUME: "resume a paused run",
    Action.RUN_END_PAUSED: "end a paused run",
    Action.RUN_END: "end an active run",
    Action.APPROVE: "approve a blocked tool call",
    Action.LESSON_PROMOTE: "promote a lesson to every later run",
    Action.POLICY_APPLY: "apply a policy change",
    Action.CONNECT: "connect a tool",
    Action.DISCONNECT: "disconnect a tool",
    Action.DOCTOR_FIX: "repair tool hooks",
    Action.UNINSTALL: "uninstall",
    Action.JUDGE_CHANGE: "change judge settings",
    Action.DECIDER_INSTALL: "install the local decider",
    Action.BOX_RUN: "run a tool in a box",
    Action.EXPORT_UNSCRUBBED: "export unscrubbed content",
    Action.RECORDER_ROTATE_KEY: "rotate the recorder key",
    Action.RECORDER_ANCHOR_SET: "change the recorder anchor",
    Action.PRESENCE_CONFIG: "change the presence settings",
    Action.SURFACES_CHANGE: "change notification or status line settings",
    Action.INIT: "set up KrewKal",
}

PRESENCE_ACTIONS: frozenset[Action] = frozenset(Action)
