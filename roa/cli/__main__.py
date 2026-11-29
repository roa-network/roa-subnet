"""``python -m roa.cli`` runs the same program as the console script ``roa``."""

from __future__ import annotations

import sys

from roa.cli.main import main

if __name__ == "__main__":
    sys.exit(main())
