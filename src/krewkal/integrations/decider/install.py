"""``krewkal judge decider install`` (docs/contracts/judge.md section 6, "Install").

1. Platform: on a Mac, at least 24 GB of memory (measured: E2B v2 on MPS uses about 10 GB);
   Linux is allowed but not measured.
2. Licence: the person types ``accept`` in the CLI after the Apache-2.0 notice is shown; the
   daemon only accepts the call with ``licence_accepted`` and a presence check.
3. An isolated environment at ``$KREWKAL_HOME/integrations/decider/venv`` made with
   ``uv venv``, and ``strands-decider`` installed with ``--require-hashes`` from the lock file
   that ships with KrewKal. KrewKal itself never imports ``strands_decider``, torch or
   transformers.
4. Weights downloaded into ``$KREWKAL_HOME/integrations/decider/hf`` by the venv's own
   ``huggingface_hub`` (which resumes an interrupted download), then hashed file by file
   into ``decider.lock.json``.

Only v2 models are offered. All commands run with a minimal environment: no provider keys,
telemetry off.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from krewkal.core.paths import KrewkalHome, atomic_write, ensure_private_dir

DEFAULT_MODEL = "StrandsAgents/strands-decider-E2B-gemma4-v2-2611"
#: v2 models only (judge.md section 6, step 5). v1 Qwen mislabelled an injection.
ALLOWED_MODELS = frozenset({DEFAULT_MODEL})
PACKAGE_PIN = "strands-decider==0.5.0"
MIN_MAC_MEMORY = 24 * 1024**3
LOCK_REQUIREMENTS = Path(__file__).with_name("decider-requirements.lock")
LICENCE_NOTICE = (
    "The decider weights ({model}) and their Gemma 4 base are published under the Apache "
    "License 2.0 (checked on the Hugging Face Hub on 2026-12-21; none is gated). The first "
    "download is about 14 GB. Note: the v1 decider training data lists ShareAlike sources "
    "and some with custom or unstated terms; read a source's own terms before you "
    "redistribute data. Type accept to continue."
)
DOWNLOAD_SCRIPT = (
    "import sys\n"
    "from huggingface_hub import snapshot_download\n"
    "path = snapshot_download(repo_id=sys.argv[1])\n"
    "print(path)\n"
)

Runner = Callable[[Sequence[str], Mapping[str, str]], "subprocess.CompletedProcess[str]"]


class DeciderError(Exception):
    """Install or serve failed; ``code`` is a short stable name."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class DeciderPaths:
    """Where the decider lives under a KrewKal home."""

    root: Path

    @classmethod
    def for_home(cls, home: KrewkalHome) -> DeciderPaths:
        """``$KREWKAL_HOME/integrations/decider``."""
        return cls(home.root / "integrations" / "decider")

    @property
    def venv(self) -> Path:
        """The isolated environment."""
        return self.root / "venv"

    @property
    def python(self) -> Path:
        """The environment's interpreter."""
        return self.venv / "bin" / "python"

    @property
    def server(self) -> Path:
        """The ``strands-decider`` command."""
        return self.venv / "bin" / "strands-decider"

    @property
    def hf_home(self) -> Path:
        """``HF_HOME`` for downloads and serving."""
        return self.root / "hf"

    @property
    def lock(self) -> Path:
        """File hashes of the downloaded weights."""
        return self.root / "decider.lock.json"


def memory_bytes() -> int:
    """Physical memory, or 0 when unknown."""
    try:
        if platform.system() == "Darwin":
            out = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            return int(out.stdout.strip() or 0)
        pages = os.sysconf("SC_PHYS_PAGES")
        return int(pages) * int(os.sysconf("SC_PAGE_SIZE"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def check_platform(system: str, machine: str, memory: int) -> None:
    """Refuse a Mac below 24 GB and platforms other than macOS on arm64 or Linux."""
    if system == "Darwin":
        if machine != "arm64":
            raise DeciderError("decider_unsupported", "the decider needs Apple silicon on a Mac")
        if memory < MIN_MAC_MEMORY:
            raise DeciderError(
                "decider_unsupported",
                "the decider needs at least 24 GB of memory on a Mac (measured: about 10 GB "
                "in use while serving)",
            )
        return
    if system != "Linux":
        raise DeciderError("decider_unsupported", "the decider runs on macOS or Linux only")


def minimal_env(paths: DeciderPaths, base: Mapping[str, str]) -> dict[str, str]:
    """No provider keys, no proxies from the person's shell, telemetry off."""
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": base.get("HOME", "/"),
        "HF_HOME": str(paths.hf_home),
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "TOKENIZERS_PARALLELISM": "false",
        "LANG": "C.UTF-8",
    }
    for key in ("UV_CACHE_DIR", "TMPDIR"):
        if base.get(key):
            env[key] = base[key]
    return env


def default_runner(argv: Sequence[str], env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    """Run one install step; output is captured (it may be long)."""
    return subprocess.run(  # noqa: S603 - argv is built here
        list(argv),
        env=dict(env),
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def _step(runner: Runner, argv: Sequence[str], env: Mapping[str, str], what: str) -> str:
    done = runner(argv, env)
    if done.returncode != 0:
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-1:] or [""]
        raise DeciderError("decider_install_failed", f"{what} failed: {tail[0][:200]}")
    return done.stdout or ""


def hash_tree(folder: Path) -> dict[str, str]:
    """``sha256:`` hash of every file below ``folder``, links followed, by relative path."""
    out: dict[str, str] = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
            out[str(path.relative_to(folder))] = "sha256:" + digest.hexdigest()
    return out


def install(  # noqa: PLR0913 - each seam is replaced in tests
    paths: DeciderPaths,
    model: str = DEFAULT_MODEL,
    *,
    environ: Mapping[str, str],
    uv: str | None = None,
    runner: Runner = default_runner,
    progress: Callable[[str], None] = lambda _text: None,
) -> dict[str, Any]:
    """Create the venv, install the locked package, download and hash the weights.

    Returns ``{model, revision, lock_sha256, files}``. Re-running resumes: an existing venv
    is reused and the download continues where it stopped.
    """
    if model not in ALLOWED_MODELS:
        raise DeciderError("decider_model_not_allowed", "only v2 decider models are offered")
    uv = uv or shutil.which("uv", path=environ.get("PATH"))
    if not uv:
        raise DeciderError("decider_install_failed", "uv was not found on PATH")
    ensure_private_dir(paths.root)
    env = minimal_env(paths, environ)
    if not paths.python.exists():
        progress("creating the isolated environment")
        _step(runner, [uv, "venv", "--python", "3.12", str(paths.venv)], env, "uv venv")
    progress(f"installing {PACKAGE_PIN} from the hash-locked requirements")
    _step(
        runner,
        [
            uv,
            "pip",
            "install",
            "--python",
            str(paths.python),
            "--require-hashes",
            "-r",
            str(LOCK_REQUIREMENTS),
        ],
        env,
        "uv pip install",
    )
    progress(f"downloading {model} (about 14 GB the first time; resumes if interrupted)")
    out = _step(
        runner, [str(paths.python), "-I", "-c", DOWNLOAD_SCRIPT, model], env, "weight download"
    )
    snapshot = Path(out.strip().splitlines()[-1]) if out.strip() else None
    if snapshot is None or not snapshot.is_dir() or paths.hf_home not in snapshot.parents:
        raise DeciderError("decider_install_failed", "the download did not report its folder")
    progress("hashing the weights")
    files = hash_tree(snapshot)
    requirements_sha = "sha256:" + hashlib.sha256(LOCK_REQUIREMENTS.read_bytes()).hexdigest()
    lock = {
        "schema": "krewkal.decider_lock/1",
        "model": model,
        "revision": snapshot.name,
        "package": PACKAGE_PIN,
        "requirements_sha256": requirements_sha,
        "files": files,
    }
    body = json.dumps(lock, indent=2, sort_keys=True) + "\n"
    atomic_write(paths.lock, body, mode=0o600)
    lock_sha = "sha256:" + hashlib.sha256(body.encode("ascii")).hexdigest()
    progress("installed")
    return {"model": model, "revision": snapshot.name, "lock_sha256": lock_sha, "files": len(files)}


def read_lock(paths: DeciderPaths) -> dict[str, Any]:
    """The install lock; raises when the decider is not installed."""
    try:
        data = json.loads(paths.lock.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DeciderError("decider_not_installed", "run krewkal judge decider install") from exc
    if not isinstance(data, dict) or data.get("schema") != "krewkal.decider_lock/1":
        raise DeciderError("decider_not_installed", "the decider lock file is not valid")
    return data


def snapshot_dir(paths: DeciderPaths, model: str, revision: str) -> Path:
    """Where ``huggingface_hub`` keeps a model revision under ``HF_HOME``."""
    if not re.match(r"^[0-9a-f]{40}$", revision):
        raise DeciderError("decider_not_installed", "the locked revision is not a commit hash")
    repo = "models--" + model.replace("/", "--")
    return paths.hf_home / "hub" / repo / "snapshots" / revision


def verify_weights(paths: DeciderPaths) -> dict[str, Any]:
    """Re-hash the weights against the lock. Raises ``decider_weights_changed``."""
    lock = read_lock(paths)
    folder = snapshot_dir(paths, str(lock["model"]), str(lock["revision"]))
    if hash_tree(folder) != lock.get("files"):
        raise DeciderError("decider_weights_changed", "the model files do not match the lock")
    return lock
