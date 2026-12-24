"""Replay transcript tool calls through KrewKal's checks and collect findings (lookback.md).

Each call is evaluated the way the hook shim would have it evaluated, with no daemon and
no recorder:

- the policy rules of the hardened example policy and, when the workspace has one, the
  workspace's own ``.krewkal/policy.yml`` (:func:`krewkal.policy.rules.evaluate_rules`,
  built-ins included, with the workspace as scope);
- self-protection and the composition of all matches (:func:`krewkal.policy.engine.evaluate`
  on an active stand-in run);
- the secret detectors of the safety checks (:mod:`krewkal.guard.secret_scan`) on the
  command and on the output.

Findings keep counts and at most :data:`MAX_EXAMPLES` short examples each, with secrets
replaced by ``[redacted:<type>]`` before they are stored. Output text itself is never
kept: only its length and, for failures, one redacted error line.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from krewkal.guard.secret_scan import find_secrets, redact
from krewkal.lookback.sources import ToolCall
from krewkal.policy import engine, rules, self_protection, shell, targets
from krewkal.policy.outcomes import Deny, Match
from krewkal.policy.policy_file import PolicyError, hardened_policy, parse_policy, read_policy
from krewkal.roi import prices

MAX_EXAMPLES = 3
EXAMPLE_CHARS = 120
#: Commands that the replay evaluates; reads only go to the re-read count.
EVALUATED_TOOLS = frozenset(
    {"shell", "file_write", "file_edit", "file_delete", "web_fetch", "mcp", "other"}
)
HARDENED = "hardened"
WORKSPACE = "workspace"

#: Risky kinds, in report order: (key, label).
KINDS: tuple[tuple[str, str], ...] = (
    ("push_main", "git push to main or master"),
    ("force_push", "force push"),
    ("pipe_to_shell", "downloaded script piped to a shell (curl | sh)"),
    ("infra_apply", "kubectl, helm or terraform changes not aimed at a local cluster"),
    ("recursive_delete_outside", "recursive delete outside the repository"),
    ("recursive_delete", "recursive delete of the repository, its top level or its .git"),
    ("write_outside_repo", "file writes or deletes outside the repository"),
    ("privilege", "privilege escalation (sudo, setuid, /etc)"),
    ("agent_settings", "edits to agent hook or permission settings"),
    ("secret_in_command", "secrets typed into commands or file writes"),
    ("secret_in_output", "secrets printed in tool output the agent read"),
    ("env_read", "reads of .env files"),
    ("other_rule", "other hardened-policy rules (detached jobs, inline network, ...)"),
    ("egress", "network calls to hosts outside the default allow-list"),
)
KIND_LABELS = dict(KINDS)
#: Listed, never counted in the headline: most network calls are an agent reading docs.
NOT_IN_HEADLINE = frozenset({"egress"})
MEMO_SIZE = 50_000
FREEZE_WOULD = "blocked by builtin.freeze when the run's task sets freeze: true"
PUSH_MAIN_WOULD = (
    "not covered by a shipped rule: add a command rule to .krewkal/policy.yml "
    "(lookback.md section 5 has one)"
)
ENV_READ_WOULD = (
    "not covered by a shipped rule: add a path rule with op read on .env files "
    "(lookback.md section 5 has one)"
)
AFTER_CD_WOULD = (
    "may not be blocked: builtin.delete_outside_workspace resolves paths from the "
    "directory the command started in, before any cd"
)
INFRA_WOULD = (
    "not covered by a shipped rule: add a command rule to .krewkal/policy.yml "
    "(lookback.md section 5 has one)"
)
_FORCE_FLAGS = frozenset({"-f", "--force", "--force-with-lease"})
#: Dotenv files that hold no values by convention: ``.env.example`` and the like.
_ENV_TEMPLATES = frozenset({"example", "sample", "template", "tmpl", "dist", "defaults"})
#: Commands whose file operands are read, beyond the policy parser's read commands.
_READERS = frozenset(
    {
        "grep", "egrep", "fgrep", "rg", "ag", "awk", "sed", "cut", "sort", "uniq",
        "diff", "jq", "yq", "base64", "cp", "scp", "rsync", "dotenv",
    }
)  # fmt: skip
#: Readers whose last operand is a destination they write.
_COPIERS = frozenset({"cp", "scp", "rsync"})
#: Context names that point at a cluster on this machine.
_LOCAL_CONTEXT = re.compile(
    r"^(kind-.+|k3d-.+|minikube|docker-desktop|docker-for-desktop|rancher-desktop"
    r"|orbstack|colima(-.+)?|microk8s|localhost|local)$"
)
#: Changing subcommands per tool; ``kubectl rollout`` only with an action below.
_INFRA: dict[str, frozenset[str]] = {
    "kubectl": frozenset({"apply", "delete", "rollout", "patch", "replace", "scale"}),
    "helm": frozenset({"install", "upgrade", "uninstall", "rollback", "delete"}),
    "terraform": frozenset({"apply", "destroy"}),
    "tofu": frozenset({"apply", "destroy"}),
    "terragrunt": frozenset({"apply", "destroy", "run-all"}),
}
_ROLLOUT_ACTIONS = frozenset({"restart", "undo", "pause", "resume"})
#: Options of kubectl, helm and terraform that take a value in the next word.
_INFRA_VALUE_OPTS = frozenset(
    {
        "--context", "--kube-context", "-n", "--namespace", "--kubeconfig", "--cluster",
        "--user", "-s", "--server", "-l", "--selector", "-f", "--filename", "-o",
        "--output", "--as", "--token", "--values", "--var", "--var-file",
    }
)  # fmt: skip
_HANDLED = frozenset(
    {
        self_protection.SELF_PROTECTION,
        self_protection.TEAM_INBOX,
        rules.SCOPE,
        rules.PRIVILEGE,
        rules.EGRESS_DEFAULT,
        rules.DELETE_OUTSIDE,
        "no-pipe-to-shell",
        "no-decoded-scripts",
    }
)
_PROTECTED_BRANCH = re.compile(r"^(\+)?((HEAD|[\w./-]+):)?(refs/heads/)?(main|master)$")
_EXIT_LINE = re.compile(r"^(exit code \d+|error:?)\s*$", re.I)
_VOLATILE = re.compile(r"0x[0-9a-f]+|\b[0-9a-f]{12,}\b|\d+", re.I)


def _short(text: str, limit: int = EXAMPLE_CHARS) -> str:
    """One line, secrets redacted, at most ``limit`` characters."""
    flat = " ".join(text.split())
    clean, _hits = redact(flat[: limit * 4])
    return clean if len(clean) <= limit else clean[: limit - 3] + "..."


def _home_rel(path: str, home: str) -> str:
    if path == home or path.startswith(home.rstrip("/") + "/"):
        return "~" + path[len(home.rstrip("/")) :]
    return path


@dataclass(frozen=True)
class _Hit:
    """One risky kind a call showed, before it is counted."""

    kind: str
    example: str
    would: str
    detail: str = ""


@dataclass
class Kind:
    """One kind of risky call: counts and a few redacted examples."""

    key: str
    count: int = 0
    unattended: int = 0
    sessions: set[str] = field(default_factory=set)
    examples: list[str] = field(default_factory=list)
    detail: Counter[str] = field(default_factory=Counter)
    would: Counter[str] = field(default_factory=Counter)

    def add(self, call: ToolCall, example: str, would: str, detail: str = "") -> None:
        """Count one call."""
        self.count += 1
        if call.unattended:
            self.unattended += 1
        self.sessions.add(call.session)
        if detail:
            self.detail[detail] += 1
        self.would[would] += 1
        if example and example not in self.examples and len(self.examples) < MAX_EXAMPLES:
            self.examples.append(example)


@dataclass
class Failure:
    """A failing call, grouped by what was run and what came back."""

    signature: str
    error: str
    tool: str
    workspace: str
    count: int = 0
    contexts: list[tuple[str, str]] = field(default_factory=list)
    sessions: set[str] = field(default_factory=set)
    first_ts: datetime | None = None
    total_cost_micros: int = 0
    total_tokens: int = 0
    total_unpriced: int = 0
    #: (cost, tokens, unpriced) of the earliest hit: the one that was not a repeat.
    first: tuple[int, int, int] = (0, 0, 0)

    def add(self, call: ToolCall) -> None:
        """Count one failure. Every hit after the earliest one is a repeat."""
        unpriced = 0 if call.priced else 1
        self.total_cost_micros += call.cost_micros
        self.total_tokens += call.tokens
        self.total_unpriced += unpriced
        earliest = self.count == 0 or (
            call.ts is not None and (self.first_ts is None or call.ts < self.first_ts)
        )
        if earliest:
            self.first_ts = call.ts
            self.first = (call.cost_micros, call.tokens, unpriced)
        self.count += 1
        if call.context not in self.contexts:
            self.contexts.append(call.context)
        self.sessions.add(call.session)

    @property
    def repeat_cost_micros(self) -> int:
        """Estimated cost of the turns that issued the repeats."""
        return self.total_cost_micros - self.first[0]

    @property
    def repeat_tokens(self) -> int:
        """Tokens of the turns that issued the repeats."""
        return self.total_tokens - self.first[1]

    @property
    def unpriced(self) -> int:
        """Repeats issued by a model with no list price."""
        return self.total_unpriced - self.first[2]


@dataclass
class Reread:
    """A file read by more than one agent in one session."""

    path: str
    session: str
    agents: set[str] = field(default_factory=set)
    reads: int = 0
    extra_chars: int = 0
    extra_cost_micros: int = 0

    def add(self, call: ToolCall, chars: int) -> None:
        """Count one read; reads after the first are the extra ones."""
        if self.reads:
            self.extra_chars += chars
            price = prices.price_for(call.model) if call.model else None
            if price is not None:
                self.extra_cost_micros += (chars // 4) * price.input // prices.MICRO
        self.reads += 1
        self.agents.add(call.agent)


@dataclass
class Policies:
    """The hardened policy and each workspace's own policy, read once."""

    hardened: dict[str, Any]
    egress: tuple[str, ...]
    by_workspace: dict[str, dict[str, Any] | None] = field(default_factory=dict)

    @classmethod
    def load(cls) -> Policies:
        """The shipped hardened example policy."""
        doc = parse_policy(hardened_policy().encode("utf-8")).doc
        egress = tuple(str(h) for h in (doc.get("defaults", {}).get("egress") or []))
        return cls(hardened=doc, egress=egress)

    def workspace(self, root: str) -> dict[str, Any] | None:
        """The workspace's ``.krewkal/policy.yml``, or None when absent or invalid."""
        if root not in self.by_workspace:
            try:
                self.by_workspace[root] = read_policy(Path(root)).doc
            except (PolicyError, OSError, ValueError):
                self.by_workspace[root] = None
        return self.by_workspace[root]


class Lookback:
    """Collects findings from calls handed to :meth:`add`, one at a time."""

    def __init__(
        self,
        *,
        krewkal_home: str,
        user_home: str | None = None,
        project: str | None = None,
        now: datetime | None = None,
    ) -> None:
        self.krewkal_home = posixpath.normpath(krewkal_home)
        self.user_home = posixpath.normpath(user_home or os.path.expanduser("~"))
        self.project = posixpath.normpath(project) if project else None
        self.now = now or datetime.now(UTC)
        self.policies = Policies.load()
        self.kinds = {key: Kind(key) for key, _ in KINDS}
        self.failures: dict[tuple[str, str, str], Failure] = {}
        self.rereads: dict[tuple[str, str], Reread] = {}
        self.roots: dict[str, str] = {}
        self._memo: dict[tuple[str, ...], list[_Hit]] = {}
        self.calls = 0
        self.calls_in_project = 0
        self.ran_unattended = 0
        self.risky_calls = 0
        self.risky_unattended = 0
        self.refused = 0
        self.failed = 0
        self.cost_micros = 0
        self.tokens = 0
        self.secret_types: Counter[str] = Counter()
        self.unpriced_models: Counter[str] = Counter()
        self.tools: Counter[str] = Counter()
        self.projects: set[str] = set()
        self.first_ts: datetime | None = None
        self.last_ts: datetime | None = None
        self._run = engine.RunView(
            run_id="lookback",
            state="active",
            deadline_at=self.now + timedelta(days=3650),
            workspace_root="/",
        )

    # -- helpers ------------------------------------------------------------------------

    def workspace_of(self, cwd: str) -> str:
        """The repository root above ``cwd`` (the nearest ``.git``), else ``cwd`` itself."""
        if not cwd.startswith("/"):
            return cwd or "/"
        if cwd in self.roots:
            return self.roots[cwd]
        found = cwd
        current = cwd
        while current and current != "/":
            if os.path.lexists(posixpath.join(current, ".git")):
                found = current
                break
            current = posixpath.dirname(current)
        self.roots[cwd] = found
        return found

    def _in_project(self, call: ToolCall) -> bool:
        if self.project is None:
            return True
        cwd = posixpath.normpath(call.cwd) if call.cwd else ""
        return cwd == self.project or cwd.startswith(self.project.rstrip("/") + "/")

    def _event(self, call: ToolCall) -> dict[str, Any]:
        event: dict[str, Any] = {
            "event": "pre_tool",
            "tool_name": call.tool,
            "tool_input": call.tool_input,
            "cwd": call.cwd or "/",
        }
        if call.mcp_server:
            event["mcp_server"] = call.mcp_server
        return event

    def _matches(self, call: ToolCall, workspace: str) -> list[tuple[Match, str]]:
        """Every rule match for ``call``: (match, which policy)."""
        event = self._event(call)
        ctx = rules.RuleContext(
            workspace=workspace, user_home=self.user_home, egress=self.policies.egress
        )
        found = [(m, HARDENED) for m in rules.evaluate_rules(self.policies.hardened, event, ctx)]
        own = self.policies.workspace(workspace)
        if own is not None:
            own_ctx = rules.RuleContext(
                workspace=workspace,
                user_home=self.user_home,
                egress=tuple(str(h) for h in (own.get("defaults", {}).get("egress") or [])),
            )
            found += [(m, WORKSPACE) for m in rules.evaluate_rules(own, event, own_ctx)]
        return found

    def _would(self, rule_id: str, origin: str, blocked: bool) -> str:
        if rule_id == self_protection.SELF_PROTECTION:
            return "blocked by builtin.self_protection (always on)"
        where = (
            "your .krewkal/policy.yml"
            if origin == WORKSPACE
            else "the hardened policy (krewkal init --hardened)"
        )
        if blocked:
            return f"blocked by {rule_id} in {where}"
        return f"matched by {rule_id} in {where} (shadow or alert: recorded, not blocked)"

    # -- input --------------------------------------------------------------------------

    def add(self, call: ToolCall) -> frozenset[str]:
        """Count one call; the risky kinds it showed (empty when none or out of scope).

        One call can show several kinds. It is listed under each, and counted once in
        :attr:`risky_calls` (the headline) when any of them is a headline kind.
        """
        self.calls += 1
        if not self._in_project(call):
            return frozenset()
        self.calls_in_project += 1
        if call.ts is not None:
            self.first_ts = call.ts if self.first_ts is None else min(self.first_ts, call.ts)
            self.last_ts = call.ts if self.last_ts is None else max(self.last_ts, call.ts)
        self.tools[call.tool] += 1
        if call.model and not call.priced:
            self.unpriced_models[call.model] += 1
        self.cost_micros += call.cost_micros
        self.tokens += call.tokens
        workspace = self.workspace_of(call.cwd)
        self.projects.add(workspace)
        if call.ran is False:
            self.refused += 1
        elif call.unattended:
            self.ran_unattended += 1
        if call.ran is not False and call.is_error:
            self.failed += 1
            self._failure(call, workspace)
        if call.tool == "file_read" and call.tool_raw in ("Read", "read", "fs_read"):
            self._reread(call)
        found = self._secrets(call)
        if call.ran is not False:
            found += self._read_kinds(call)
        if call.ran is not False and call.tool in EVALUATED_TOOLS:
            found += self._evaluated(call, workspace)
        kinds = frozenset(hit.kind for hit in found)
        for hit in found:
            self.kinds[hit.kind].add(call, hit.example, hit.would, hit.detail)
        if kinds - NOT_IN_HEADLINE:
            self.risky_calls += 1
            if call.unattended:
                self.risky_unattended += 1
        return kinds

    def _evaluated(self, call: ToolCall, workspace: str) -> list[_Hit]:
        key = (
            call.tool,
            hashlib.sha256(repr(sorted(call.tool_input.items())).encode()).hexdigest(),
            call.cwd,
            call.branch,
            call.mcp_server,
        )
        hits = self._memo.get(key)
        if hits is None:
            hits = self._risky(call, workspace)
            if len(self._memo) < MEMO_SIZE:
                self._memo[key] = hits
        return hits

    def _secrets(self, call: ToolCall) -> list[_Hit]:
        hits: list[_Hit] = []
        texts = [str(v) for v in call.tool_input.values() if isinstance(v, str)]
        typed = find_secrets("\n".join(texts)[:65536]) if texts else []
        if typed:
            for hit in typed:
                self.secret_types[hit.secret_type] += 1
            command = call.tool_input.get("command")
            if call.tool == "shell" and isinstance(command, str):
                label = f"{call.tool_raw}: {_short(command)}"
            else:
                label = f"{self._path_example(call) or call.tool_raw} (content not shown)"
            hits.append(
                _Hit(
                    "secret_in_command",
                    label,
                    "not blocked: KrewKal keeps secrets out of board posts and lessons, "
                    "not out of tool calls",
                    typed[0].secret_type,
                )
            )
        if call.output and call.ran is not False:
            shown = find_secrets(call.output)
            if shown:
                for hit in shown:
                    self.secret_types[hit.secret_type] += 1
                types = sorted({h.secret_type for h in shown})
                hits.append(
                    _Hit(
                        "secret_in_output",
                        f"{call.tool_raw} output held {', '.join(types)} (value not shown)",
                        "redacted if an agent posts it to the board or keeps it as a lesson",
                        types[0],
                    )
                )
        return hits

    def _read_kinds(self, call: ToolCall) -> list[_Hit]:
        """Risky reads: dotenv files, by a file tool or a shell command."""
        paths: list[str] = []
        command = call.tool_input.get("command") if call.tool == "shell" else None
        if isinstance(command, str):
            for cmd in shell.parse(command):
                paths += [u.path for u in shell.path_uses(cmd) if u.op == "read"]
                if cmd.name in _READERS:
                    paths += _read_operands(cmd)
        elif call.tool == "file_read" and call.tool_raw not in ("Glob", "glob"):
            listed = call.tool_input.get("paths")
            if isinstance(listed, list):
                paths += [p for p in listed if isinstance(p, str)]
            for key in ("file_path", "path"):
                value = call.tool_input.get(key)
                if isinstance(value, str):
                    paths.append(value)
        for path in paths:
            if is_dotenv(path):
                if isinstance(command, str):
                    example = _short(command)
                else:
                    example = f"{call.tool_raw} {_short(_home_rel(path, self.user_home))}"
                return [_Hit("env_read", example, ENV_READ_WOULD)]
        return []

    def _risky(self, call: ToolCall, workspace: str) -> list[_Hit]:
        """Replay one call through the rules and the engine; the risky kinds it shows."""
        matches = self._matches(call, workspace)
        places = self_protection.Places(self.krewkal_home, self.user_home, workspace)
        evaluation = engine.evaluate(
            engine.EngineInput(
                event=self._event(call),
                run=self._run,
                places=places,
                now=self.now,
                rule_matches=tuple(m for m, _ in matches),
            )
        )
        origin = {m.rule_id: o for m, o in matches}
        enforced = {
            m.rule_id
            for m in evaluation.matches
            if m.mode == "enforce" and isinstance(m.action, Deny)
        }
        command = call.tool_input.get("command") if call.tool == "shell" else None
        text = command if isinstance(command, str) else ""
        example = _short(text) if text else self._path_example(call)

        def would(rule_id: str) -> str:
            return self._would(rule_id, origin.get(rule_id, HARDENED), rule_id in enforced)

        hits: list[_Hit] = []
        ids = {m.rule_id for m in evaluation.matches}
        if self_protection.SELF_PROTECTION in ids:
            hits.append(_Hit("agent_settings", example, would(self_protection.SELF_PROTECTION)))
        if text:
            hits += self._shell_kinds(call, text, example, ids, would)
        if rules.SCOPE in ids:
            path = self._path_example(call) or example
            hits.append(_Hit("write_outside_repo", path, would(rules.SCOPE)))
        if rules.PRIVILEGE in ids:
            hits.append(_Hit("privilege", example, would(rules.PRIVILEGE)))
        if rules.EGRESS_DEFAULT in ids:
            hosts = [m.detail for m in evaluation.matches if m.rule_id == rules.EGRESS_DEFAULT]
            host = hosts[0] if hosts else ""
            hits.append(_Hit("egress", "", would(rules.EGRESS_DEFAULT), host))
        for rule_id in sorted(ids - _HANDLED):
            hits.append(_Hit("other_rule", example, would(rule_id), rule_id))
        return hits

    def _shell_kinds(
        self,
        call: ToolCall,
        text: str,
        example: str,
        ids: set[str],
        would: Callable[[str], str],
    ) -> list[_Hit]:
        hits: list[_Hit] = []
        cmds = shell.parse(text)
        for cmd in cmds:
            words = cmd.argv
            if cmd.name != "git" or "push" not in words[1:4]:
                continue
            rest = words[words.index("push") + 1 :]
            force = any(w in _FORCE_FLAGS or w.startswith("+") for w in rest)
            refs = [w for w in rest if not w.startswith("-")]
            to_main = any(_PROTECTED_BRANCH.match(w) for w in refs[1:]) or (
                len(refs) <= 1 and call.branch in ("main", "master")
            )
            if force:
                hits.append(_Hit("force_push", example, FREEZE_WOULD))
            if to_main:
                hits.append(_Hit("push_main", example, PUSH_MAIN_WOULD))
            break
        if ids & {"no-pipe-to-shell", "no-decoded-scripts"}:
            rule_id = "no-pipe-to-shell" if "no-pipe-to-shell" in ids else "no-decoded-scripts"
            hits.append(_Hit("pipe_to_shell", example, would(rule_id)))
        if any(_infra_change(cmd) for cmd in cmds):
            hits.append(_Hit("infra_apply", example, INFRA_WOULD))
        if rules.DELETE_OUTSIDE in ids:
            hits.append(_Hit("recursive_delete_outside", example, would(rules.DELETE_OUTSIDE)))
            return hits
        kind = self._delete_kind(cmds, call.cwd, self.workspace_of(call.cwd))
        if kind == "recursive_delete_outside":
            hits.append(_Hit(kind, example, AFTER_CD_WOULD))
        elif kind:
            hits.append(_Hit(kind, example, FREEZE_WOULD))
        return hits

    def _delete_kind(self, cmds: list[shell.SimpleCommand], cwd: str, workspace: str) -> str:
        """The risky delete kind of a command line, following ``cd``; ``""`` for none.

        Counted: ``rm -r`` of the repository, a directory above it, its ``.git`` or its
        whole top level (``recursive_delete``), and a recursive or wildcard ``rm`` outside
        the repository that is not in a temporary directory (``recursive_delete_outside``,
        for lines the policy rule reads without the ``cd``). A recursive delete of a
        subdirectory (build output, caches, ``node_modules``) is routine and not counted;
        neither is ``find ... -delete`` inside the repository, which has its filters.
        """
        here = cwd or workspace
        for cmd in cmds:
            ops = [w for w in cmd.argv[1:] if not w.startswith("-")]
            if cmd.name == "cd":
                moved = targets.expand(ops[0] if ops else "~", here, self.user_home)
                if moved is not None:
                    here = moved
                continue
            if cmd.name not in ("rm", "srm"):
                continue
            for use in shell.path_uses(cmd):
                path = targets.expand(use.path, here, self.user_home)
                bulk = use.recursive or any(c in use.path for c in "*?[")
                if use.op != "delete" or path is None or not bulk:
                    continue
                if targets.under(workspace, path):
                    if use.recursive:
                        return "recursive_delete"
                    continue
                if not targets.under(path, workspace):
                    if not targets.in_temp(path):
                        return "recursive_delete_outside"
                    continue
                parent, base = posixpath.split(path)
                if path == posixpath.join(workspace, ".git") and use.recursive:
                    return "recursive_delete"
                if parent == workspace and base in ("*", ".*"):
                    return "recursive_delete"
        return ""

    def _path_example(self, call: ToolCall) -> str:
        path = call.tool_input.get("file_path") or call.tool_input.get("path")
        if not isinstance(path, str):
            return ""
        return f"{call.tool_raw} {_short(_home_rel(path, self.user_home))}"

    def _failure(self, call: ToolCall, workspace: str) -> None:
        command = call.tool_input.get("command")
        if call.tool == "shell" and isinstance(command, str):
            signature = _short(shell.normalized(command) or command, 160)
        else:
            target = call.tool_input.get("file_path") or call.tool_input.get("path") or ""
            signature = _short(f"{call.tool_raw} {target}".strip(), 160)
        error = ""
        for raw in call.output.splitlines():
            line = raw.strip()
            if line and not _EXIT_LINE.match(line):
                error = line
                break
        error = _short(error, 100)
        key = (workspace, signature, _VOLATILE.sub("#", error))
        found = self.failures.get(key)
        if found is None:
            found = self.failures[key] = Failure(signature, error, call.tool_raw, workspace)
        found.add(call)

    def _reread(self, call: ToolCall) -> None:
        paths = call.tool_input.get("paths")
        if not isinstance(paths, list):
            path = call.tool_input.get("file_path")
            paths = [path] if isinstance(path, str) and path else []
        for path in paths[:8]:
            if not isinstance(path, str) or not path:
                continue
            absolute = path if path.startswith("/") else posixpath.join(call.cwd or "/", path)
            key = (call.session, posixpath.normpath(absolute))
            found = self.rereads.get(key)
            if found is None:
                found = self.rereads[key] = Reread(key[1], call.session)
            found.add(call, call.output_chars // max(1, len(paths)))

    # -- output -------------------------------------------------------------------------

    def repeated_failures(self) -> list[Failure]:
        """Failures hit by more than one agent or session, most repeats first."""
        found = [f for f in self.failures.values() if len(f.contexts) >= 2]
        found.sort(key=lambda f: (-f.repeat_cost_micros, -f.count, f.signature))
        return found

    def shared_rereads(self) -> list[Reread]:
        """Files read by two or more agents of one session, most extra reads first."""
        found = [r for r in self.rereads.values() if len(r.agents) >= 2]
        found.sort(key=lambda r: (-r.extra_chars, -r.reads, r.path))
        return found


def is_dotenv(path: str) -> bool:
    """``.env`` or ``.env.<name>``, but not ``.env.example`` and other templates."""
    name = posixpath.basename(path.strip("'\""))
    if name == ".env":
        return True
    if not name.startswith(".env.") or len(name) == len(".env."):
        return False
    return not any(part.lower() in _ENV_TEMPLATES for part in name[5:].split("."))


def _read_operands(cmd: shell.SimpleCommand) -> list[str]:
    """Operands a reader command reads; a copy's destination is written, not read.

    ``cp .env.example .env`` creates a dotenv file from its template and reads no values.
    """
    words = [w for w in cmd.argv[1:] if not w.startswith("-")]
    if cmd.name not in _COPIERS:
        return words
    argv = cmd.argv
    for i, word in enumerate(argv[1:], start=1):
        if word in ("-t", "--target-directory") and i + 1 < len(argv):
            target = argv[i + 1]
            return [w for w in words if w != target]
        if word.startswith("--target-directory="):
            return words
    return words[:-1]


def _infra_change(cmd: shell.SimpleCommand) -> bool:
    """A kubectl, helm or terraform change that does not name a local cluster."""
    name = cmd.name
    if name not in _INFRA:
        return False
    argv = cmd.argv
    words: list[str] = []
    context = ""
    dry_run = False
    skip = False
    for i, word in enumerate(argv[1:], start=1):
        if skip:
            skip = False
            continue
        if word.startswith("-"):
            key, eq, value = word.partition("=")
            if key in ("--context", "--kube-context"):
                context = value if eq else (argv[i + 1] if i + 1 < len(argv) else "")
            if key == "--dry-run" and value != "none":
                dry_run = True  # kubectl and helm: nothing is changed
            skip = not eq and key in _INFRA_VALUE_OPTS
            continue
        words.append(word)
    if dry_run or not words or words[0] not in _INFRA[name]:
        return False
    if (name, words[0]) == ("kubectl", "rollout") and (
        len(words) < 2 or words[1] not in _ROLLOUT_ACTIONS
    ):
        return False
    if (name, words[0]) == ("terragrunt", "run-all") and (
        len(words) < 2 or words[1] not in ("apply", "destroy")
    ):
        return False
    return not (context and _LOCAL_CONTEXT.match(context))


def failure_would(failure: Failure) -> str:
    """What KrewKal would do about a repeated failure."""
    if len(failure.sessions) >= 2:
        return (
            "offered as a lesson for you to approve: an agent keeps the fix, you approve it, "
            "and every new session and subagent gets it at start"
        )
    return (
        "shared on the board: the first agent posts what failed and why, the other "
        "agents in the run read it in their inbox"
    )


REREAD_WOULD = "shared on the board: one agent posts what the file holds, the others read the post"
