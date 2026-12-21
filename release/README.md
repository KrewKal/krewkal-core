# Release

Build, SBOM (CycloneDX), cosign signing, the checksummed install script and the Homebrew formula live here.

`install.sh` installs KrewKal into its own virtual environment with `uv tool install` and changes nothing else; `krewkal init` does the setup after a presence check:

```sh
sh install.sh [SOURCE]   # SOURCE: a wheel, a directory, or a requirement; default the KrewKal git repository
```

The opt-in journey test `tests/journeys/test_new_user_claude_code.py` runs it against a wheel built from the checkout. The default source is the private repository, so it works today only for people with access. There is no published package, no hosted copy of the script and no checksum for it yet; those, the SBOM, signing and the Homebrew formula are still to do. No release has been made.
