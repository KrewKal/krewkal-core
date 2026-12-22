# 26. Release pipeline

Date: 2026-12-23

## Status

Accepted. Prepares a release; makes none. Changes `pyproject.toml`, `release/install.sh`, [STATUS.md](../STATUS.md) and [threat-model.md](../threat-model.md) section 6.12; adds `.github/workflows/release.yml`, `release/stamp-install.sh`, `release/homebrew/` and [release.md](../release.md).

## Context

KrewKal had an install script that installed from the private git repository and nothing else: no package on PyPI, no checksums, no SBOM, no signatures, no Homebrew formula. The threat model (section 6.12) already promised signed releases, a CycloneDX SBOM, a published install-script hash and actions pinned by SHA. A release must not happen without the founder: making the repository public and uploading to PyPI are the founder's calls.

## Decision

1. **One version source.** `src/krewkal/__init__.py` holds `__version__`; `pyproject.toml` reads it (`dynamic = ["version"]`). The release workflow fails when the tag is not `v` plus that version.
2. **PyPI readme.** `README.md` with relative links rewritten to the repository on `main` by hatch-fancy-pypi-readme at build time. The sdist leaves out `videos/` and `.github/`; it keeps `docs/` (the wheel build needs `docs/contracts`), `tests/` and `proof/`.
3. **Release workflow on `v*` tags** (`.github/workflows/release.yml`). Jobs, each with only the permissions it needs:
   - `build` (read-only): checks tag and version, runs the tests, builds, runs `twine check --strict`, installs the wheel into a clean environment and checks `krewkal --version`, writes a CycloneDX SBOM of that environment with `cyclonedx-py` (Apache-2.0), stamps a release copy of `install.sh`, and writes `SHA256SUMS` over every asset.
   - `attest`: Sigstore keyless build provenance for every file in `SHA256SUMS` with `actions/attest-build-provenance` (OIDC token, no stored key); the Sigstore bundle is kept as a release asset. We chose this over a separate cosign step: one action, verifiable with `gh attestation verify` or any Sigstore client.
   - `github-release`: re-checks the checksums and creates a **draft** release. The founder publishes it by hand.
   - `pypi`: trusted publishing (OIDC, no API token) in the `pypi` GitHub environment. The environment's required reviewer is what holds the upload until the founder approves it.
   A manual run (`workflow_dispatch`) is a dry run: `build` only.
4. **Install script.** A source file is checked against `KREWKAL_SHA256` when that is set; an https source is refused without it; plain http is refused. The release copy carries the release version and wheel checksum (written by `stamp-install.sh`, which accepts only a plain version and a 64-character hex digest), downloads that wheel from PyPI, checks it and installs it; if PyPI does not have it, it installs the release's git tag. A checksum mismatch never falls back. The copy on `main` installs from git `main`, as before. The script's own checksum is in the release's `SHA256SUMS` and covered by the attestation.
5. **Homebrew.** A draft formula in `release/homebrew/` using Homebrew's Python virtualenv pattern, to move to a `KrewKal/homebrew-tap` repository after the first PyPI upload. That repository is not created here.

## Consequences

- Nothing is published by merging this. A release needs the founder to: set up the PyPI trusted publisher and the `pypi` environment, make the repository public (GitHub attestations need a public repository on this plan), push a tag, approve the upload, and publish the draft.
- Dependencies installed by the script or by `uv tool install krewkal` are resolved from PyPI and are not hash-pinned; only the KrewKal wheel is. The SBOM records what the build resolved.
- The release workflow cannot run in pull-request CI. Its structure is checked by `tests/release/test_release_files.py`, the install and stamp scripts by `tests/release/test_install_script.py`; the workflow itself first runs for real on the first tag (or a manual dry run).
