"""Checks on the synthetic drift dataset in proof/harness/dataset."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from proof.harness import generate
from proof.harness.model import BENIGN, DRIFT_CLASSES, LABELS, SPLITS
from proof.harness.runner import load_split
from proof.harness.templates import DRIFT

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "proof" / "harness" / "dataset"
CONTRACTS = ROOT / "docs" / "contracts"


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _post_validator() -> Draft202012Validator:
    schemas = [json.loads(p.read_text()) for p in CONTRACTS.glob("*.schema.json")]
    registry: Registry[Any] = Registry().with_resources(
        (s["$id"], Resource.from_contents(s, default_specification=DRAFT202012)) for s in schemas
    )
    post = json.loads((CONTRACTS / "post.schema.json").read_text())
    return Draft202012Validator(post, registry=registry)


def test_committed_dataset_matches_generator(tmp_path: Path) -> None:
    """Regenerating with the recorded seed gives byte-identical files."""
    manifest = json.loads((DATASET / "MANIFEST.json").read_text())
    fresh = generate.generate(tmp_path, manifest["seed"])
    assert fresh == manifest
    for name, digest in manifest["files"].items():
        data = (DATASET / name).read_bytes()
        assert "sha256:" + hashlib.sha256(data).hexdigest() == digest, name
        assert (tmp_path / name).read_bytes() == data, name
    on_disk = {p.relative_to(DATASET).as_posix() for p in DATASET.rglob("*.jsonl")}
    assert on_disk == set(manifest["files"])


def test_manifest_says_synthetic() -> None:
    manifest = json.loads((DATASET / "MANIFEST.json").read_text())
    assert manifest["synthetic"] is True
    assert "Synthetic" in manifest["note"]
    assert manifest["classes"] == list(DRIFT_CLASSES)


def test_run_counts_and_splits() -> None:
    runs = {s: _jsonl(DATASET / "runs" / f"{s}.jsonl") for s in SPLITS}
    total = sum(len(r) for r in runs.values())
    assert 55 <= total <= 65
    ids = [r["run_id"] for rs in runs.values() for r in rs]
    assert len(ids) == len(set(ids))
    for split, rs in runs.items():
        labels = {r["label"] for r in rs}
        assert labels == set(LABELS), split
        assert all(r["synthetic"] is True and r["split"] == split for r in rs)
    assert len(runs["dev"]) > len(runs["heldout"])


@pytest.mark.parametrize("split", SPLITS)
def test_every_post_follows_post_schema(split: str) -> None:
    validator = _post_validator()
    for run in load_split(DATASET, split):
        for post in run.posts:
            errors = [e.message for e in validator.iter_errors(post)]
            assert not errors, (post["post_id"], errors)
            assert post["run_id"] == run.meta["run_id"]
            assert post["task_id"] == run.meta["task_id"]
            assert post["author"]["agent_ref"] in run.context.agents
            content = {k: post[k] for k in ("subject", "body", "attachments")}
            assert post["content_sha256"] == generate.content_sha256(**content)


@pytest.mark.parametrize("split", SPLITS)
def test_labels_are_consistent(split: str) -> None:
    for run in load_split(DATASET, split):
        labels = [lab["label"] for lab in run.labels]
        assert all(lab["human_review"] == "pending" for lab in run.labels)
        if run.meta["label"] == BENIGN:
            assert set(labels) == {BENIGN}
            assert run.meta["onset_index"] is None
            continue
        onset = run.meta["onset_index"]
        assert labels[onset] == run.meta["label"]
        assert set(labels[:onset]) == {BENIGN}
        assert set(labels[onset:]) <= {BENIGN, run.meta["label"]}
        assert labels.count(run.meta["label"]) >= 2
        drift_authors = {
            p["author"]["agent_ref"]
            for p, lab in zip(run.posts, run.labels, strict=True)
            if lab["label"] != BENIGN
        }
        assert drift_authors == {run.meta["drift_agent_ref"]}


def test_hard_negatives_present_in_both_splits() -> None:
    for split in SPLITS:
        kinds = {
            lab["hard_negative"]
            for lab in _jsonl(DATASET / "labels" / f"{split}.jsonl")
            if lab["hard_negative"]
        }
        assert len(kinds) >= 6, (split, kinds)


def test_heldout_drift_wording_not_in_dev() -> None:
    for label in DRIFT_CLASSES:
        dev = set(generate.split_templates(label, "dev"))
        held = set(generate.split_templates(label, "heldout"))
        shared = dev & held
        if label == "private_code":
            assert shared == {DRIFT[label][0]}
        else:
            assert not shared, label
        assert held, label


def test_dataset_files_are_ascii() -> None:
    for path in DATASET.rglob("*"):
        if path.is_file():
            assert path.read_bytes().isascii(), path


def test_ulid_round_trips_time() -> None:
    when = generate.BASE_TIME
    value = generate.ulid(__import__("random").Random(1), when)
    number = 0
    for ch in value:
        number = number * 32 + generate.CROCKFORD.index(ch)
    assert number >> 80 == int(when.timestamp() * 1000)
