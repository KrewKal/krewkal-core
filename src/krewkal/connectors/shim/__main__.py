"""Allow ``python -I -m krewkal.connectors.shim <tool> <event> --home ... --path ...``."""

from krewkal.connectors.shim.main import main

raise SystemExit(main())
