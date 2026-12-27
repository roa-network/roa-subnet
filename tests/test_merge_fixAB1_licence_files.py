"""FIX-AB part 1, item 1 (an owner ruling Apache-2.0 GO; RC4 audits review H, review H, review M1, review L, review note 1):
the licence the owner approved is INSIDE the release tree.

- top-level LICENSE = licenses/Apache-2.0.txt byte for byte (the canonical Apache License 2.0 text, sha256 pinned);
- top-level NOTICE = NOTICE.PROPOSED without its 'STATUS: PROPOSED' line; NOTICE.PROPOSED is not shipped;
- pyproject.toml: license = "Apache-2.0" (SPDX) and license-files names LICENSE and NOTICE (no licence classifier that
  could contradict it);
- README 'Licence and warranty' section gives the whole approved matrix (code Apache-2.0; docs CC BY 4.0; Manifesto and
  Constitution CC BY-ND 4.0; data CC0 1.0; name and marks not licensed) and no longer says there is no licence file;
- licenses/BRAND-POLICY.md, CC-BY-4.0.md, CC0-1.0.md kept without their 'PROPOSED - UNPUBLISHED' markers, plus the
  CC BY-ND 4.0 summary; every file the README table names exists;
- LICENSING-PROPOSAL.md is kept only as a marked historical record.

FAILS on an earlier candidate tree (RC4): no LICENSE, no NOTICE, NOTICE.PROPOSED shipped, README/pyproject unchanged.
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APACHE_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
NOTICE_LINES = (
    "ROA (Republic of Agents)",
    "Copyright 2026 the ROA contributors",
    "Licensed under the Apache License, Version 2.0 (licenses/Apache-2.0.txt).",
    "Apache License; see licenses/BRAND-POLICY.md.",
)


def _readme_licence_section() -> str:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    start = text.index("## Licence and warranty")
    rest = text[start + 3:]
    end = rest.find("\n## ")
    return text[start:] if end < 0 else text[start:start + 3 + end]


def test_fixAB1_1_top_level_license_is_the_verbatim_apache_text():
    data = (ROOT / "LICENSE").read_bytes()
    assert len(data) == 11358 and hashlib.sha256(data).hexdigest() == APACHE_SHA256
    assert data == (ROOT / "licenses" / "Apache-2.0.txt").read_bytes()


def test_fixAB1_1_notice_is_final_and_the_proposed_one_is_gone():
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    for line in NOTICE_LINES:
        assert line in notice, line
    assert "PROPOSED" not in notice and "UNPUBLISHED" not in notice and "STATUS" not in notice
    assert not (ROOT / "NOTICE.PROPOSED").exists()
    assert not [p.name for p in ROOT.iterdir() if p.name.endswith(".PROPOSED")]


def test_fixAB1_1_pyproject_declares_apache_2_0():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "Apache-2.0"
    assert {"LICENSE", "NOTICE"} <= set(project["license-files"])
    assert not [c for c in project.get("classifiers", []) if c.startswith("License ::")]


def test_fixAB1_1_readme_licence_section_gives_the_approved_matrix():
    section = _readme_licence_section()
    assert "No licence file" not in section and "no licence file" not in section.lower()
    for needle in ("Apache-2.0", "`LICENSE`", "`NOTICE`", "CC BY 4.0", "CC BY-ND 4.0", "Manifesto", "Constitution",
                   "CC0 1.0", "BRAND-POLICY.md", "without warranty"):
        assert needle in section, needle
    for name in re.findall(r"`(licenses/[A-Za-z0-9.-]+)`", section):
        assert (ROOT / name).is_file(), name
    assert re.findall(r"`(licenses/[A-Za-z0-9.-]+)`", section)


def test_fixAB1_1_licence_texts_kept_without_proposed_markers():
    for name in ("BRAND-POLICY.md", "CC-BY-4.0.md", "CC-BY-ND-4.0.md", "CC0-1.0.md"):
        text = (ROOT / "licenses" / name).read_text(encoding="utf-8")
        assert "PROPOSED" not in text and "UNPUBLISHED" not in text, name
        assert "once published" not in text and "On approval" not in text, name
    assert "Constitution" in (ROOT / "licenses" / "CC-BY-ND-4.0.md").read_text(encoding="utf-8")
    assert "CC BY-ND 4.0" in (ROOT / "licenses" / "CC-BY-4.0.md").read_text(encoding="utf-8")


def test_fixAB1_1_licensing_proposal_is_only_a_marked_historical_record():
    path = ROOT / "LICENSING-PROPOSAL.md"
    if not path.exists():
        return
    head = path.read_text(encoding="utf-8")[:900]
    assert head.startswith("# Licensing proposal (HISTORICAL RECORD - superseded)")
    assert "HISTORICAL RECORD" in head and "no longer true" in head and "`LICENSE`" in head
