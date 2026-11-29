"""The repository itself must pass its own secret scan.

The scan is run without the deny list (the list of owner, host and address names is
kept outside the repository and is required before anything leaves the build machine;
tests/test_v3_public_names.py covers names inside the tree).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN = ROOT / "scripts" / "secret_scan.sh"


def test_the_repository_passes_its_own_secret_scan() -> None:
    result = subprocess.run(
        ["bash", str(SCAN), "--no-denylist", str(ROOT)], capture_output=True, text=True, timeout=600
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-3000:]
    assert result.stdout.startswith("secret_scan: clean")
