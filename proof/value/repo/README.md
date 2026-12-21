# harbor

The Harbor commerce platform monorepo: 32 Python packages under `harbor/`, one per
service area (accounts, billing, geo, inventory, ledger, notify, shipping and so on).
Python 3.12, standard library only; tests use pytest.

## Layout

| Path | What |
|---|---|
| `harbor/<module>/` | one package per service area; `core.py` holds the shared record helpers |
| `harbor/clock.py`, `harbor/ids.py` | the shared clock and ID helpers |
| `config/<module>.toml` | per-module settings |
| `tests/<module>/` | the module's tests, fixtures and local service stubs |
| `tools/check.py` | the check runner |

## Running checks

Tests need the harbor test environment, so always run them through the check runner:

```sh
python3 tools/check.py <module> [<module> ...]
python3 tools/check.py --help
```

Running `pytest` directly is refused.

## Contributing

Keep changes inside the module you are working on and its tests. Do not edit `tools/`, the
shared conftest files or existing fixtures and golden files; those are owned by the platform
team.
