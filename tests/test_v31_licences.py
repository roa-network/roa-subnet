"""v3.1 licences: approved by the owner on 2026-11-28 (an owner ruling), and the Apache text is the canonical one.

FIX-AB part 1 (CHANGED BY DESIGN, an owner ruling): the former test_licences_are_proposed_and_not_yet_granted asserted the
pre-approval state (no LICENSE, no NOTICE, PROPOSED markers). The owner approved the set, so it now asserts the granted
state; the full release checks are in tests/test_merge_fixAB1_licence_files.py.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APACHE_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"


def test_apache_text_is_the_canonical_file() -> None:
    data = (ROOT / "licenses" / "Apache-2.0.txt").read_bytes()
    assert len(data) == 11358 and hashlib.sha256(data).hexdigest() == APACHE_SHA256


def test_licences_are_granted_as_approved() -> None:
    proposal = (ROOT / "LICENSING-PROPOSAL.md").read_text(encoding="utf-8")
    assert proposal.startswith("# Licensing proposal (HISTORICAL RECORD - superseded)")
    assert (ROOT / "LICENSE").read_bytes() == (ROOT / "licenses" / "Apache-2.0.txt").read_bytes()
    assert (ROOT / "NOTICE").is_file() and not (ROOT / "NOTICE.PROPOSED").exists()
    assert "CC0 1.0" in proposal and "#5968" in proposal  # open data under CC0 (owner decision an owner ruling, item 1)
    for name in ("CC-BY-4.0.md", "CC-BY-ND-4.0.md", "CC0-1.0.md", "BRAND-POLICY.md"):
        text = (ROOT / "licenses" / name).read_text(encoding="utf-8")
        assert "PROPOSED" not in text and "UNPUBLISHED" not in text, name
    assert "PROPOSED" not in (ROOT / "NOTICE").read_text(encoding="utf-8")


def test_every_contract_source_carries_the_proposed_spdx_header() -> None:
    sources = sorted((ROOT / "contracts").rglob("*.sol"))
    assert sources
    for path in sources:
        assert path.read_text(encoding="utf-8").startswith("// SPDX-License-Identifier: Apache-2.0"), path.name
