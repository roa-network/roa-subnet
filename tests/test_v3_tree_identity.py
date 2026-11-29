"""The tests must exercise THIS tree, not another copy of the package.

The v3 tree started as a copy of the v2 tree. A Python environment may still hold an
editable install of the older copy; this test fails loudly if the imported package
comes from anywhere but the repository that holds this test file.
"""

from __future__ import annotations

from pathlib import Path

import roa


def test_package_is_imported_from_this_tree() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    package_dir = Path(roa.__file__).resolve().parent
    assert package_dir == repo_root / "roa", (
        f"roa was imported from {package_dir}, expected {repo_root / 'roa'}"
    )
