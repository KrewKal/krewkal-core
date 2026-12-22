# Homebrew formula (draft)

`krewkal.rb` is a draft. Nothing has been published: there is no tap repository, and the formula cannot be finished until the sdist is on PyPI, because it installs that sdist and its dependencies into a private virtual environment (Homebrew's `Language::Python::Virtualenv` pattern).

## When the first PyPI release exists

1. Create a public repository `KrewKal/homebrew-tap` (the `homebrew-` prefix lets people run `brew tap KrewKal/tap`). Add a README and an Apache-2.0 `LICENSE`.
2. Copy `krewkal.rb` to `Formula/krewkal.rb` in that repository.
3. In it, set `url` to the sdist's "Source" URL from <https://pypi.org/project/krewkal/#files> and `sha256` to the sdist's line in the release's `SHA256SUMS` (it is also on the PyPI file page).
4. Generate the dependency resources from the published sdist:

   ```sh
   brew tap KrewKal/tap "$PWD"          # or after pushing: brew tap KrewKal/tap
   brew update-python-resources KrewKal/tap/krewkal
   ```

5. Check it on macOS (Apple silicon) and Linux:

   ```sh
   brew install --build-from-source KrewKal/tap/krewkal
   brew test KrewKal/tap/krewkal
   brew audit --strict --online KrewKal/tap/krewkal
   brew style KrewKal/tap/krewkal
   ```

6. Commit and push. People then install with `brew install KrewKal/tap/krewkal`.

For every later release, bump `url` and `sha256` (`brew bump-formula-pr --url <new sdist URL> KrewKal/tap/krewkal`, or by hand) and run `brew update-python-resources` again when dependencies change.

## Notes

- `depends_on "rust" => :build` is there because `cryptography` and `rpds-py` build from source under Homebrew. Drop it if Homebrew later bottles them as separate formulae and the formula uses those instead.
- The formula's test runs `krewkal --version` and `krewkal --help` only. It does not run `krewkal init`, which asks for a presence check and connects agent tools.
- homebrew-core is a later step: it asks for a notable, stable project; the tap comes first.
