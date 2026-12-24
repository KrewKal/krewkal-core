# Releasing KrewKal

The exact steps to publish a KrewKal release. Only the founder runs the steps marked **founder**: approving the PyPI upload and publishing the GitHub release. Nothing in CI publishes on its own. Design: [ADR 0026](adr/0026-release-pipeline.md).

What a release produces, from `.github/workflows/release.yml` on a `v*` tag:

| Asset | What it is |
|---|---|
| `krewkal-X.Y.Z-py3-none-any.whl`, `krewkal-X.Y.Z.tar.gz` | The wheel and sdist, uploaded to PyPI after approval |
| `krewkal-X.Y.Z.cdx.json` | CycloneDX SBOM of the wheel installed with its dependencies |
| `install.sh` | Release copy of the install script, pinned to this release's wheel checksum |
| `SHA256SUMS` | SHA-256 of every asset above |
| `krewkal-X.Y.Z.sigstore.json` | Sigstore bundle of the build provenance for every file in `SHA256SUMS` |

## One-time setup (founder)

Do these once, before the first tag. Only step 1 is done. The trusted-publisher values are exact: PyPI matches them character for character against the token GitHub sends, and a typo shows up only as a failed upload.

1. **Make the repository public** (done): `KrewKal/krewkal-core` is public. Build provenance attestations need a public repository on the current plan; without one the `attest` job fails and no draft release is made.
2. **Create the `pypi` environment**: Settings, Environments, New environment, name `pypi`.
   - Required reviewers: add yourself. Leave "Prevent self-review" unticked: you push the tag and approve it.
   - Deployment branches and tags: "Selected branches and tags", add the tag rule `v*`.
   - Add no secrets; trusted publishing needs none.
3. **Register the PyPI trusted publisher** (pending publisher, since the project does not exist on PyPI yet): sign in to pypi.org with an account that has 2FA, Account settings, Publishing, "Add a new pending publisher", GitHub:
   - PyPI project name: `krewkal`
   - Owner: `KrewKal`
   - Repository name: `krewkal-core`
   - Workflow name: `release.yml`
   - Environment name: `pypi`

   The name `krewkal` was free on PyPI when this was written (2026-12-23); a pending publisher does not reserve it, the first upload does.
4. **Create the `testpypi` environment** (for the TestPyPI dry run): Settings, Environments, New environment, name `testpypi`. No required reviewers (a TestPyPI upload is throwaway and only a manual run makes one); deployment branches: "Selected branches and tags", add the branch rule `main`. No secrets.
5. **Register the TestPyPI trusted publisher**: TestPyPI is a separate site with separate accounts. Create an account on test.pypi.org (with 2FA), then Account settings, Publishing, "Add a new pending publisher", GitHub:
   - PyPI project name: `krewkal`
   - Owner: `KrewKal`
   - Repository name: `krewkal-core`
   - Workflow name: `release.yml`
   - Environment name: `testpypi`
6. **Protect tags** (recommended): Settings, Rules, Rulesets, New tag ruleset for `v*`: restrict creation and deletion to yourself, block force pushes.

## Each release

1. **Pick the version** (PEP 440, for example `0.1.0`, `0.1.0rc1`). On a branch:
   - set `__version__` in `src/krewkal/__init__.py`;
   - move the "Unreleased" entries in `CHANGELOG.md` under `## X.Y.Z - YYYY-MM-DD`;
   - update `docs/STATUS.md` if what is published changes.

   Open a pull request, wait for CI, merge.
2. **Dry run** (optional, recommended for the first release): Actions, Release, "Run workflow" on `main`. It runs the tests, builds, checks the metadata, installs the wheel, runs `krewkal lookback --demo` from it, writes the SBOM and checksums, and keeps them as the `release-assets` workflow artifact. Nothing is attested, released or uploaded. Download the artifact and look at it.

   **TestPyPI dry run** (recommended once, after setup steps 4 and 5): the same "Run workflow", with **testpypi** ticked. The build gets a unique `X.Y.Z.devN` version (N is the workflow run number; only the runner's copy changes, nothing is committed), because TestPyPI, like PyPI, never accepts the same file name twice. The `testpypi` job uploads it with trusted publishing, downloads the wheel back from TestPyPI, checks that its SHA-256 matches the build, and runs `krewkal --version` and `krewkal lookback --demo` from it. Nothing reaches PyPI. To try it by hand:

   ```sh
   uvx --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ \
       --index-strategy unsafe-best-match --from "krewkal==X.Y.Z.devN" krewkal lookback --demo
   ```

   Use this only for the dry run: mixing indexes lets a package of the same name on TestPyPI stand in for the real one.
3. **Tag** the merge commit on `main` and push the tag:

   ```sh
   git switch main && git pull --ff-only
   git tag -s vX.Y.Z -m "KrewKal X.Y.Z"     # or -a if you do not sign tags
   git push origin vX.Y.Z
   ```

   The workflow fails early if the tag is not `v` plus `__version__`.
4. **Watch the workflow**: `gh run watch` or the Actions tab. `build`, `attest` and `github-release` run on their own. `github-release` creates a **draft** release with every asset. `pypi` then waits for approval.
5. **Check the draft** before approving anything:

   ```sh
   mkdir /tmp/krewkal-X.Y.Z && cd /tmp/krewkal-X.Y.Z
   gh release download vX.Y.Z --repo KrewKal/krewkal-core
   sha256sum --check SHA256SUMS                  # shasum -a 256 -c SHA256SUMS on macOS
   gh attestation verify krewkal-X.Y.Z-py3-none-any.whl --repo KrewKal/krewkal-core
   gh attestation verify install.sh --repo KrewKal/krewkal-core
   sh install.sh ./krewkal-X.Y.Z-py3-none-any.whl && krewkal --version
   ```

6. **Approve the PyPI upload (founder)**: open the waiting run, "Review deployments", tick `pypi`, Approve. The job uploads the wheel and sdist with trusted publishing (and PyPI's own attestations). To stop the release instead, Reject; nothing reaches PyPI.
7. **Publish the GitHub release (founder)**: Releases, the draft `vX.Y.Z`, Edit, "Publish release". Until then the release copy of `install.sh` is visible only to repository members.
8. **Check the published install** on a clean machine or temporary HOME:

   ```sh
   curl -fsSLO https://github.com/KrewKal/krewkal-core/releases/download/vX.Y.Z/install.sh
   curl -fsSLO https://github.com/KrewKal/krewkal-core/releases/download/vX.Y.Z/SHA256SUMS
   sha256sum --check --ignore-missing SHA256SUMS
   sh install.sh          # downloads the wheel from PyPI and checks its SHA-256
   krewkal doctor
   uv tool install krewkal==X.Y.Z   # the plain PyPI route also works
   uvx krewkal lookback --demo      # the line the README leads with
   ```

   Then update the README status line ("Not released yet") and the "Until the first release" fallback lines, and `docs/STATUS.md`, in a pull request. They stay as they are until the upload has happened.

9. **Homebrew** (after the first PyPI upload): follow `release/homebrew/README.md` to create the `KrewKal/homebrew-tap` repository and finish the formula. For later releases, bump the formula's `url` and `sha256`.

## If something goes wrong

- **Workflow failed before `github-release`**: nothing was released. Fix on `main`, delete the tag (`git push origin :refs/tags/vX.Y.Z && git tag -d vX.Y.Z`), and tag again.
- **Draft exists but the upload was rejected or failed**: delete the draft release and the tag, fix, and release a new tag. PyPI never accepts the same file name twice, so do not reuse a version that reached PyPI.
- **A bad version reached PyPI**: yank it on pypi.org (Manage, Releases, Options, Yank) with a reason, then release a fixed version. Yanking keeps pinned installs working and hides the version from new resolves.
- **Install script checksum mismatch reported by a user**: treat it as a possible supply-chain problem. Compare the user's file with the release asset and its attestation before anything else; see `SECURITY.md`.

## Presence helper

The macOS presence helper (Touch ID or password) is compiled with `swiftc` on the user's machine; no release ships a prebuilt helper yet. The release workflow has a marked hook point in the `build` job (`HOOK POINT: presence helper`) where a prebuilt helper is to be built, its SHA-256 pinned into the package and the binary added to the release assets, so `SHA256SUMS`, the SBOM and the attestation cover it. Until that lands, a Mac compiles the helper with the Xcode command line tools, and that locally built helper is only ad-hoc signed. Only a development build (a version containing `dev`, such as the TestPyPI dry-run build) accepts an ad-hoc helper. A tagged release build accepts only a helper signed by the KrewKal Developer ID team, and `RELEASE_TEAM_ID` in `src/krewkal/core/presence/macos_auth.py` is still unset, so on a tagged release every helper is refused: macOS presence approvals are unavailable and actions that need them stay blocked (`krewkal doctor` shows presence as failed). Decide before the first tag whether to ship like that or to wait for the presence-release work (Developer ID signing and a prebuilt, hash-pinned helper).

## What is not covered

- Dependencies are resolved from PyPI at install time and are not hash-pinned by the script; the SBOM records what the release build resolved.
- No hosted copy of the install script outside GitHub releases (no `krewkal.dev/install.sh` yet). If one is added, publish its SHA-256 next to it and keep it byte-identical to the release asset.
- No Homebrew tap, no homebrew-core formula, no container image.
