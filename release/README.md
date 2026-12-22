# Release

The release tooling lives here and in `.github/workflows/release.yml`. [docs/release.md](../docs/release.md) has the steps to publish; [ADR 0023](../docs/adr/0023-release-pipeline.md) the design. No release has been made and nothing is published.

| File | What it does |
|---|---|
| `install.sh` | Installs KrewKal into its own virtual environment with `uv tool install` and changes nothing else; `krewkal init` does the setup after a presence check. POSIX sh. |
| `stamp-install.sh` | Writes the release copy of `install.sh` with the release version and wheel SHA-256 filled in. Run by the release workflow. |
| `homebrew/krewkal.rb` | Draft Homebrew formula (Python virtualenv pattern) for a future `KrewKal/homebrew-tap`; see `homebrew/README.md`. |

## install.sh

```sh
sh install.sh [SOURCE]
```

Where it installs from, first match wins:

1. `SOURCE`, else `$KREWKAL_SOURCE`: a wheel or sdist file, an https URL of one, a directory, or any requirement uv understands. When `KREWKAL_SHA256` is set, a file is checked against it before anything is installed; an https URL is refused without it; plain http is refused.
2. The release copy attached to a GitHub release: the wheel of that release from PyPI, checked against the SHA-256 stamped into the script. If PyPI does not have it yet, the release's git tag.
3. The KrewKal git repository (`main`). The repository is private today, so this works only for people with access.

A checksum mismatch always stops the install and never falls back to another source. Check the script itself against the release's `SHA256SUMS` (and `gh attestation verify install.sh --repo KrewKal/krewkal-core`) before running it. Dependencies come from PyPI and are not hash-pinned by the script.

Tests: `tests/release/test_install_script.py` runs both scripts with `sh` (dash on Linux CI) against stand-in `uv` and `curl`; `tests/release/test_release_files.py` checks the workflow, package metadata and formula. The opt-in journey `tests/journeys/test_new_user_claude_code.py` installs a wheel built from the checkout with the script.
