"""Allow ``python -m krewkal.daemon --home <path>``."""

from krewkal.daemon.main import main

raise SystemExit(main())
