"""FIX-Z part 3, finding Z3-5 (RC2 audits review M2, review L, review L1) - renamed and widened in FIX-AA part 2 (item 6):
the release tree holds no leftover artefacts ANYWHERE (the FIX-Z version looked only in 8 named folders and its file name
held a word that release filters flag).

The whole tree under the release root (the folder that holds roa/) is walked: every top-level file and every folder,
whatever its name. Only tool caches that are never shipped are skipped (__pycache__, .pytest_cache, .git). Refused:
- files named like edit leftovers (.before-*, .bak, .orig, .rej, *~, .swp, .tmp, .old);
- folders named like a fix round's work or copy folders (fix*-backup, fix*-removed, *-partial*, *.before-*, *.orig).

FAILS on the fixZ work folder (an earlier candidate tree holds fixZ1-backup/ ... fixZ6-backup/ and fixZ3-removed/ with the two
tests/test_defs_j1_j7.py.before-fix* copies). On a clean release tree built from the manifest it passes (a guard).
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import os
import re

from roa.economy import market as M

#: tool caches that are never shipped (nothing else is skipped)
SKIP_DIRS = ("__pycache__", ".pytest_cache", ".git")
FILE_ARTEFACT = re.compile(r"(\.before-|\.bak$|\.bak\.|\.orig$|\.rej$|~$|\.swp$|\.tmp$|\.old$)")
DIR_ARTEFACT = re.compile(r"(^fix[A-Za-z0-9]*-?(backup|removed)|backup$|-removed$|-partial|\.before-|\.orig$)",
                          re.IGNORECASE)


def _root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(M.__file__))))


def _leftovers(root):
    found = []
    for folder, dirs, files in os.walk(root):
        bad = [name for name in dirs if name not in SKIP_DIRS and DIR_ARTEFACT.search(name)]
        found += [os.path.relpath(os.path.join(folder, name), root) + "/" for name in bad]
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        found += [os.path.relpath(os.path.join(folder, name), root) for name in files if FILE_ARTEFACT.search(name)]
    return sorted(found)


def test_fixZ3_5_no_leftover_artefact_anywhere_in_the_tree():
    root = _root()
    assert os.path.isdir(os.path.join(root, "roa"))
    assert os.path.isdir(os.path.join(root, "tests"))
    found = _leftovers(root)
    assert found == [], found
    assert not os.path.exists(os.path.join(root, "tests", "test_defs_j1_j7.py.before-fixP"))
    assert not os.path.exists(os.path.join(root, "tests", "test_defs_j1_j7.py.before-fixU"))


def test_fixZ3_5_walk_sees_top_level_and_any_folder(tmp_path):
    """The checker itself: a leftover at the top level or in a folder no list names is found."""
    (tmp_path / "roa").mkdir()
    (tmp_path / "README.md.before-fixQ").write_text("x")
    (tmp_path / "odd" / "deep").mkdir(parents=True)
    (tmp_path / "odd" / "deep" / "x.py.orig").write_text("x")
    (tmp_path / "fixQ1-backup").mkdir()
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "y.bak").write_text("x")
    found = _leftovers(str(tmp_path))
    assert "README.md.before-fixQ" in found
    assert os.path.join("odd", "deep", "x.py.orig") in found
    assert "fixQ1-backup/" in found
    assert not any(name.startswith("__pycache__") for name in found)
