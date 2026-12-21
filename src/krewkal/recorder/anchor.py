"""Anchoring signed checkpoints to a protected, separate git remote.

Implements docs/contracts/recorder.md section 5. Each anchored checkpoint is committed as
``anchors/<chain_id>/<seq as 12 digits>.json`` together with ``anchors/<chain_id>/keys.jsonl``.
Commits are built with git plumbing in a scratch bare repository and pushed as a fast
forward: this module never amends, rewrites or force-pushes, and it refuses to replace an
anchored file with different bytes.

The remote's branch protection (no force push, no deletion) is what makes the anchor
trustworthy; the push credential alone does not. Reading anchors for ``verify --anchors``
walks every commit on the branch, so a later commit that deletes or edits an anchored
file is reported rather than hidden.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

__all__ = [
    "AnchorConfig",
    "AnchorConflictError",
    "AnchorError",
    "AnchorView",
    "GitAnchor",
    "anchor_path",
]

_BRANCH: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,200}")
_GIT_CONFIG: Final = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "user.name=krewkal-recorder",
    "-c",
    "user.email=recorder@krewkal.invalid",
)
_EMPTY_TREE_MSG: Final = "krewkal anchor"


class AnchorError(RuntimeError):
    """The anchor remote could not be read or written."""


class AnchorConflictError(AnchorError):
    """The remote already holds different bytes for an anchored path."""


@dataclass(frozen=True)
class AnchorConfig:
    """Where anchors go: a git remote URL (or path) and a branch the agents cannot write."""

    remote: str
    branch: str

    def __post_init__(self) -> None:
        if not self.remote or self.remote.startswith("-") or "\n" in self.remote:
            raise ValueError("anchor remote is malformed")
        if not _BRANCH.fullmatch(self.branch) or ".." in self.branch:
            raise ValueError("anchor branch is malformed")
        if self.branch.endswith((".lock", "/")) or "//" in self.branch:
            raise ValueError("anchor branch is malformed")


def anchor_path(chain_id: str, seq: int) -> str:
    """Path of one anchored checkpoint inside the anchor branch."""
    return f"anchors/{chain_id}/{seq:012d}.json"


@dataclass
class AnchorView:
    """Everything ever committed under ``anchors/<chain_id>/`` on the anchor branch."""

    head: str | None
    checkpoints: dict[int, list[bytes]] = field(default_factory=dict)
    """Each anchored seq and every distinct content it had in any commit."""
    keys: list[bytes] = field(default_factory=list)
    """Every distinct content of ``keys.jsonl``."""


class GitAnchor:
    """Pushes and reads anchors with the ``git`` command line.

    ``workdir`` is a scratch bare repository the recorder owns. ``env`` is added to the
    environment of every git call (for example ``GIT_SSH_COMMAND`` for a deploy key).
    """

    def __init__(
        self,
        config: AnchorConfig,
        workdir: Path,
        env: Mapping[str, str] | None = None,
        git: str = "git",
    ) -> None:
        self.config = config
        self.workdir = workdir
        self.git = git
        base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        base.update({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1"})
        base.update(env or {})
        self._env = base

    def _git(
        self,
        repo: Path,
        *args: str,
        stdin: bytes | None = None,
        check: bool = True,
        index: Path | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        argv = [self.git, *_GIT_CONFIG, "-C", str(repo), *args]
        env = self._env if index is None else {**self._env, "GIT_INDEX_FILE": str(index)}
        # argv is built here from validated config; no shell is involved.
        result = subprocess.run(  # noqa: S603
            argv, input=stdin, capture_output=True, env=env, check=False, timeout=120
        )
        if check and result.returncode != 0:
            message = result.stderr.decode("utf-8", errors="replace").strip()
            raise AnchorError(f"git {args[0]} failed: {message[:400]}")
        return result

    def _ensure_repo(self, repo: Path) -> None:
        if not (repo / "HEAD").exists():
            repo.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._git(repo, "init", "--quiet", "--bare")

    def _fetch(self, repo: Path) -> str | None:
        """Fetch the anchor branch into ``refs/krewkal/anchor``; None if it does not exist."""
        ref = f"refs/heads/{self.config.branch}"
        listed = self._git(repo, "ls-remote", "--heads", "--", self.config.remote, ref)
        if not listed.stdout.strip():
            return None
        self._git(
            repo,
            "fetch",
            "--quiet",
            "--no-tags",
            "--",
            self.config.remote,
            f"+{ref}:refs/krewkal/anchor",
        )
        return self._git(repo, "rev-parse", "refs/krewkal/anchor").stdout.decode().strip()

    def _blob(self, repo: Path, tree_ish: str, path: str) -> bytes | None:
        result = self._git(repo, "cat-file", "blob", f"{tree_ish}:{path}", check=False)
        return result.stdout if result.returncode == 0 else None

    def push(self, chain_id: str, checkpoints: list[tuple[int, bytes]], keys: bytes) -> str:
        """Commit checkpoints (seq and exact line bytes) and the keys file, then push.

        Returns the commit id now at the head of the anchor branch. Raises
        :class:`AnchorConflictError` if the remote holds different bytes for any path, and
        :class:`AnchorError` for any other failure. Retries once if the push races.
        """
        repo = self.workdir
        self._ensure_repo(repo)
        for attempt in range(2):
            base = self._fetch(repo)
            commit = self._build_commit(repo, base, chain_id, checkpoints, keys)
            if commit == base and base is not None:
                return base
            pushed = self._git(
                repo,
                "push",
                "--quiet",
                "--",
                self.config.remote,
                f"{commit}:refs/heads/{self.config.branch}",
                check=False,
            )
            if pushed.returncode == 0:
                return commit
            if attempt == 1:
                message = pushed.stderr.decode("utf-8", errors="replace").strip()
                raise AnchorError(f"git push failed: {message[:400]}")
        raise AnchorError("unreachable")  # pragma: no cover

    def _build_commit(
        self,
        repo: Path,
        base: str | None,
        chain_id: str,
        checkpoints: list[tuple[int, bytes]],
        keys: bytes,
    ) -> str:
        changes: dict[str, bytes] = {}
        for seq, line in checkpoints:
            path = anchor_path(chain_id, seq)
            content = line.rstrip(b"\n") + b"\n"
            existing = self._blob(repo, base, path) if base else None
            if existing is None:
                changes[path] = content
            elif existing != content:
                raise AnchorConflictError(f"{path} already holds a different checkpoint")
        keys_path = f"anchors/{chain_id}/keys.jsonl"
        existing_keys = self._blob(repo, base, keys_path) if base else None
        if existing_keys is not None and not keys.startswith(existing_keys):
            raise AnchorConflictError(f"{keys_path} on the remote is not a prefix of local keys")
        if existing_keys != keys:
            changes[keys_path] = keys
        if not changes and base is not None:
            return base
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index"
            self._git(repo, "read-tree", *([base] if base else ["--empty"]), index=index)
            for path, content in sorted(changes.items()):
                blob = self._git(repo, "hash-object", "-w", "--stdin", stdin=content)
                sha = blob.stdout.decode().strip()
                self._git(
                    repo,
                    "update-index",
                    "--add",
                    "--cacheinfo",
                    f"100644,{sha},{path}",
                    index=index,
                )
            tree = self._git(repo, "write-tree", index=index).stdout.decode().strip()
        seqs = ",".join(str(seq) for seq, _ in checkpoints) or "keys"
        parents = ["-p", base] if base else []
        message = f"{_EMPTY_TREE_MSG} {chain_id} {seqs}\n".encode()
        made = self._git(repo, "commit-tree", tree, *parents, stdin=message)
        return made.stdout.decode().strip()

    def read(self, chain_id: str) -> AnchorView:
        """Fetch the anchor branch read-only into a temporary repository and collect files.

        Every commit reachable from the branch head is inspected, so a path whose
        content changed or that was deleted in a later commit still shows its history.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "anchor.git"
            self._ensure_repo(repo)
            head = self._fetch(repo)
            view = AnchorView(head=head)
            if head is None:
                return view
            commits = self._git(repo, "rev-list", head).stdout.decode().split()
            prefix = f"anchors/{chain_id}/"
            blobs: dict[str, set[str]] = {}
            for commit in commits:
                listing = self._git(repo, "ls-tree", "-r", commit, "--", prefix).stdout
                for row in listing.decode().splitlines():
                    meta, _, path = row.partition("\t")
                    blobs.setdefault(path, set()).add(meta.split()[2])
            for path, shas in sorted(blobs.items()):
                contents = sorted(
                    self._git(repo, "cat-file", "blob", sha).stdout for sha in sorted(shas)
                )
                name = path[len(prefix) :]
                if name == "keys.jsonl":
                    view.keys = contents
                elif re.fullmatch(r"[0-9]{12}\.json", name):
                    view.checkpoints[int(name[:12])] = contents
            return view
