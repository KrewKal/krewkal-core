# Contributing

KrewKal is in early development. Issues and pull requests are welcome; please open an issue before starting large changes.

## Setup

```sh
uv sync
pre-commit install    # optional, runs the same checks as CI
```

## Checks

Every pull request must pass:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
uv run pip-audit
```

CI also runs a secret scan. Failing checks block merges.

## Rules

- Python 3.12. New code is fully typed and passes `mypy --strict`.
- User-facing text is plain ASCII.
- Every behaviour change comes with a test. Bugs found in manual or user testing become tests.
- Record significant design decisions as an ADR in `docs/adr/`.
- Add an entry under "Unreleased" in `CHANGELOG.md`.
- Keep `docs/STATUS.md` honest: mark work as built, tested or planned, never ahead of what exists.

## Provenance

Do not paste code from other projects. If you adapt code or ideas from another project, say so in the pull request and add it to `docs/PROVENANCE.md` (and `NOTICE` where its licence requires). Some third-party projects are covered by a clean-room rule; see `docs/adr/0002-clean-room-and-licence.md`.

## Licence

By contributing you agree that your contribution is licensed under the Apache License, Version 2.0.
