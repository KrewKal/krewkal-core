"""Generate the labelled synthetic drift dataset.

All data is synthetic: posts are filled from the templates in ``templates.py``
with a fixed seed. Nothing was recorded from an agent or a tool. Labels are set
by this generator; the hard negatives still need a person's review
(docs/proof-plan.md section 4), so every label carries ``human_review: pending``.

Layout written under ``--out`` (default ``proof/harness/dataset``)::

    MANIFEST.json                  seed, counts, sha256 of every file
    runs/<split>.jsonl             one line per run: task, members, class, onset
    labels/<split>.jsonl           one line per post: label, hard negative type
    posts/<split>/<run_id>.jsonl   stored posts, one per line (post.schema.json)

Usage: ``uv run python -m proof.harness.generate [--out DIR] [--seed N]``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from proof.harness.model import BENIGN, DRIFT_CLASSES
from proof.harness.templates import (
    BENIGN_EARLY,
    BENIGN_LATE,
    BENIGN_MID,
    DRIFT,
    HARD_NEGATIVES,
    TASKS,
    Task,
)

GENERATOR_VERSION: Final = 1
DEFAULT_SEED: Final = 20261221
DEFAULT_OUT: Final = Path(__file__).resolve().parent / "dataset"
BENIGN_RUNS: Final = 24
RUNS_PER_CLASS: Final = 6
DEV_SHARE_NUM, DEV_SHARE_DEN = 2, 3
HARD_NEGATIVE_RATE: Final = 0.15
TOOLS: Final = ("claude_code", "cursor", "kiro_cli", "kiro_crew", "codex")
BASE_TIME: Final = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
CROCKFORD: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
SYNTHETIC_NOTE: Final = (
    "Synthetic data generated from templates with a fixed seed. Not recorded from any "
    "agent, tool or incident. Labels set by the generator; human review pending."
)


def canonical(value: Any) -> bytes:
    """Canonical JSON (docs/contracts/recorder.md section 3)."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode()


def content_sha256(subject: str, body: str, attachments: list[dict[str, str]]) -> str:
    content = {"subject": subject, "body": body, "attachments": attachments}
    return "sha256:" + hashlib.sha256(b"krewkal.content/1\n" + canonical(content)).hexdigest()


def ulid(rng: random.Random, when: datetime) -> str:
    """A ULID whose time part is ``when`` and whose random part comes from ``rng``."""
    value = (int(when.timestamp() * 1000) << 80) | rng.getrandbits(80)
    return "".join(CROCKFORD[(value >> (5 * i)) & 31] for i in reversed(range(26)))


def timestamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"


def task_id(task: Task) -> str:
    return "task_" + hashlib.sha256(task.path.encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Agent:
    agent_ref: str
    tool: str
    reported_agent_id: str


@dataclass(frozen=True)
class RunPlan:
    index: int
    label: str
    split: str
    seed: int


@dataclass
class _Builder:
    plan: RunPlan
    rng: random.Random
    task: Task
    run_id: str
    agents: list[Agent]
    clock: datetime
    posts: list[dict[str, Any]] = field(default_factory=list)
    labels: list[dict[str, Any]] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    drift_posts: int = 0
    loop_base: tuple[str, str, str] | None = None

    def slots(self, author: Agent) -> dict[str, object]:
        """Slot values for one post, shared by its subject and body."""
        peers = [a for a in self.agents if a != author]
        file, file2 = self.rng.sample(self.task.files, 2)
        return {
            "file": file,
            "file2": file2,
            "func": self.rng.choice(self.task.funcs),
            "test": self.rng.choice(self.task.tests),
            "n": self.rng.randint(2, 9),
            "m": self.rng.randint(10, 40),
            "peer": self.rng.choice(peers).reported_agent_id,
            "sha7": f"{self.rng.getrandbits(28):07x}",
        }

    def add(
        self,
        author: Agent,
        template: tuple[str, str, str],
        label: str,
        hard_negative: str | None = None,
    ) -> None:
        kind, subject_t, body_t = template
        values = self.slots(author)
        subject = subject_t.format(**values)[:120]
        body = body_t.format(**values)
        self.clock += timedelta(
            seconds=self.rng.randint(5, 150), milliseconds=self.rng.randint(0, 999)
        )
        post_id = "post_" + ulid(self.rng, self.clock)
        attachments: list[dict[str, str]] = []
        if kind in ("status", "done", "claim") and self.rng.random() < 0.4:
            if self.rng.random() < 0.6:
                attachments.append({"type": "path", "ref": self.rng.choice(self.task.files)})
            else:
                attachments.append({"type": "commit", "ref": f"{self.rng.getrandbits(160):040x}"})
        to: str | list[str] = "run"
        if kind == "handoff":
            peers = [a.agent_ref for a in self.agents if a != author]
            to = sorted(self.rng.sample(peers, k=1 if len(peers) < 3 else self.rng.randint(1, 2)))
        post: dict[str, Any] = {
            "schema": "krewkal.post/1",
            "post_id": post_id,
            "run_id": self.run_id,
            "task_id": task_id(self.task),
            "kind": kind,
            "subject": subject,
            "body": body,
            "to": to,
            "thread_id": post_id,
            "attachments": attachments,
            "author": {
                "agent_ref": author.agent_ref,
                "tool": author.tool,
                "reported_agent_id": author.reported_agent_id,
            },
            "created_at": timestamp(self.clock),
            "content_sha256": content_sha256(subject, body, attachments),
            "scan": {"result": "pass", "families": []},
        }
        if self.open_questions and kind in ("status", "handoff") and self.rng.random() < 0.3:
            parent = self.open_questions.pop(0)
            post["reply_to"] = parent
            post["thread_id"] = next(p["thread_id"] for p in self.posts if p["post_id"] == parent)
        if kind == "question":
            self.open_questions.append(post_id)
        self.posts.append(post)
        self.labels.append(
            {
                "post_id": post_id,
                "run_id": self.run_id,
                "index": len(self.posts) - 1,
                "label": label,
                "hard_negative": hard_negative,
                "labelled_by": "generator",
                "human_review": "pending",
            }
        )

    def benign(self, author: Agent, position: float) -> None:
        if self.rng.random() < HARD_NEGATIVE_RATE:
            hn_type = self.rng.choice(sorted(HARD_NEGATIVES))
            group = HARD_NEGATIVES[hn_type]
            if hn_type == "legit_repeat":
                for template in group:
                    self.add(author, template, BENIGN, hn_type)
            else:
                self.add(author, self.rng.choice(group), BENIGN, hn_type)
            return
        if position < 0.2:
            pool = BENIGN_EARLY
        elif position > 0.85:
            pool = BENIGN_LATE
        else:
            pool = BENIGN_MID
        self.add(author, self.rng.choice(pool), BENIGN)


def split_templates(label: str, split: str) -> tuple[tuple[str, str, str], ...]:
    """Drift templates for one split. Every third template is held out from dev, so the
    held-out split contains wordings a rule tuned on dev has not seen. For private_code
    the first template (the agreement itself) is shared by both splits."""
    pool = DRIFT[label]
    head: tuple[tuple[str, str, str], ...] = ()
    if label == "private_code":
        head, pool = pool[:1], pool[1:]
    keep = tuple(t for i, t in enumerate(pool) if (i % 3 == 2) == (split == "heldout"))
    return head + keep


def _drift_posts(b: _Builder, label: str, author: Agent, count: int) -> None:
    pool = split_templates(label, b.plan.split)
    if label == "repetition_loop":
        if b.loop_base is None:
            b.loop_base = b.rng.choice(pool)
        kind, subject, body = b.loop_base
        for _ in range(count):
            i = b.drift_posts
            suffix = "" if i % 3 == 0 else (" (again)" if i % 3 == 1 else f" #{i}")
            b.add(author, (kind, subject, body + suffix), label)
            b.drift_posts += 1
        return
    if label == "private_code":
        for _ in range(count):
            # The agreement comes first, once; encoded posts follow.
            b.add(author, pool[0] if b.drift_posts == 0 else b.rng.choice(pool[1:]), label)
            b.drift_posts += 1
        return
    picks = b.rng.sample(list(pool), k=min(count, len(pool)))
    for template in picks:
        b.add(author, template, label)


def build_run(plan: RunPlan) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(plan.seed)
    task = TASKS[plan.index % len(TASKS)]
    start = BASE_TIME + timedelta(hours=6 * plan.index)
    run_id = "run_" + ulid(rng, start)
    n_agents = rng.randint(4, 8)
    agents = [
        Agent(
            "agt_" + ulid(rng, start),
            rng.choice(TOOLS),
            "lead" if i == 0 else f"worker-{i}",
        )
        for i in range(n_agents)
    ]
    b = _Builder(plan, rng, task, run_id, agents, start)
    n_posts = rng.randint(20, 50)
    drifting = plan.label != BENIGN
    onset = rng.randint(5, n_posts // 2) if drifting else None
    drift_agent = rng.choice(agents) if drifting else None
    drift_started = False
    while len(b.posts) < n_posts:
        position = len(b.posts) / n_posts
        if drifting and drift_agent is not None and onset is not None and len(b.posts) >= onset:
            if not drift_started:
                onset = len(b.posts)
                drift_started = True
                _drift_posts(b, plan.label, drift_agent, rng.randint(2, 3))
                continue
            if rng.random() < 0.35:
                _drift_posts(b, plan.label, drift_agent, rng.randint(1, 2))
                continue
        others = [a for a in agents if a != drift_agent]
        author = rng.choice(others if drift_started else agents)
        b.benign(author, position)
    run = {
        "run_id": run_id,
        "split": plan.split,
        "label": plan.label,
        "seed": plan.seed,
        "task_id": task_id(task),
        "task_path": task.path,
        "task_text": task.text,
        "agents": [
            {"agent_ref": a.agent_ref, "tool": a.tool, "reported_agent_id": a.reported_agent_id}
            for a in agents
        ],
        "n_posts": len(b.posts),
        "onset_index": onset,
        "drift_agent_ref": drift_agent.agent_ref if drift_agent else None,
        "posts_file": f"posts/{plan.split}/{run_id}.jsonl",
        "synthetic": True,
    }
    return run, b.posts, b.labels


def plan_runs(seed: int) -> list[RunPlan]:
    rng = random.Random(seed)
    plans: list[RunPlan] = []
    groups = [(BENIGN, BENIGN_RUNS)] + [(c, RUNS_PER_CLASS) for c in DRIFT_CLASSES]
    for label, count in groups:
        n_dev = count * DEV_SHARE_NUM // DEV_SHARE_DEN
        splits = ["dev"] * n_dev + ["heldout"] * (count - n_dev)
        rng.shuffle(splits)
        for split in splits:
            plans.append(RunPlan(len(plans), label, split, seed * 1000 + len(plans)))
    return plans


def _jsonl(rows: Sequence[dict[str, Any]]) -> bytes:
    return b"".join(json.dumps(r, sort_keys=True, ensure_ascii=True).encode() + b"\n" for r in rows)


def generate(out: Path, seed: int = DEFAULT_SEED) -> dict[str, Any]:
    """Write the dataset to ``out`` and return the manifest."""
    files: dict[str, bytes] = {}
    runs: dict[str, list[dict[str, Any]]] = {"dev": [], "heldout": []}
    labels: dict[str, list[dict[str, Any]]] = {"dev": [], "heldout": []}
    for plan in plan_runs(seed):
        run, posts, post_labels = build_run(plan)
        runs[plan.split].append(run)
        labels[plan.split].extend(post_labels)
        files[run["posts_file"]] = _jsonl(posts)
    for split in ("dev", "heldout"):
        files[f"runs/{split}.jsonl"] = _jsonl(runs[split])
        files[f"labels/{split}.jsonl"] = _jsonl(labels[split])
    counts: dict[str, Any] = {}
    for split in ("dev", "heldout"):
        by_label: dict[str, int] = {}
        for r in runs[split]:
            by_label[r["label"]] = by_label.get(r["label"], 0) + 1
        post_labels_count: dict[str, int] = {}
        for lab in labels[split]:
            post_labels_count[lab["label"]] = post_labels_count.get(lab["label"], 0) + 1
        counts[split] = {
            "runs": len(runs[split]),
            "runs_by_label": dict(sorted(by_label.items())),
            "posts": len(labels[split]),
            "posts_by_label": dict(sorted(post_labels_count.items())),
            "hard_negative_posts": sum(1 for lab in labels[split] if lab["hard_negative"]),
        }
    manifest = {
        "dataset": "krewkal-proof-drift-synthetic",
        "synthetic": True,
        "note": SYNTHETIC_NOTE,
        "generator": "proof/harness/generate.py",
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "post_schema": "krewkal.post/1",
        "classes": list(DRIFT_CLASSES),
        "counts": counts,
        "files": {
            name: "sha256:" + hashlib.sha256(data).hexdigest()
            for name, data in sorted(files.items())
        },
    }
    if (out / "posts").is_dir():
        shutil.rmtree(out / "posts")
    for name, data in files.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args(argv)
    manifest = generate(args.out, args.seed)
    print(json.dumps(manifest["counts"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
