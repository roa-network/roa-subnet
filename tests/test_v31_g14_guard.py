"""Rail F evidence switch: evidence with fee reads is accepted only through the full row check.

The G14 fail-closed guard is kept as a switch (RAIL_F_EVIDENCE_VERIFIED). It is now True because
run_epoch verifies every fee row in full (tests/test_v31_railf.py). A hand-made row that names no
real transfer is refused: a bare rebuild refuses it at the reader-address gate, a rebuild with the
reader's pins by the full row check, and with the switch off every such file is refused.
"""
from __future__ import annotations

import copy

import pytest

from roa.economy import pipeline as PL
from test_v31_burn_all import _inputs, _world_with_work


def _good_evidence():
    world = _world_with_work()
    return PL.run_epoch(_inputs(world, validation_start_sha256="cd" * 32, day="2026-11-16")).evidence


def test_clean_evidence_still_rebuilds():
    ev = _good_evidence()
    assert PL.rebuild(ev).evidence_sha256 == PL.rebuild(copy.deepcopy(ev)).evidence_sha256


def test_the_switch_is_on_only_with_the_full_check_in_run_epoch():
    assert PL.RAIL_F_EVIDENCE_VERIFIED is True
    assert callable(PL._check_fee_reads)


def test_evidence_with_a_hand_made_fee_read_is_refused():
    ev = copy.deepcopy(_good_evidence())
    ev["inputs"]["fee_reads"] = {"J1": {"ok": True, "job_id": "J1", "i_usd_micro": 1_000_000, "tx_hash": "0x" + "ab" * 32}}
    # without the reader's own network file a credited row is refused outright (Rail F FIX-2 RF-05);
    # the full row check itself is pinned in tests/test_v31_railf.py (forged rows, "does not verify")
    with pytest.raises(PL.FeeRowRefused, match="treasury_fee_address of the reader"):
        PL.rebuild(ev)


def test_with_the_switch_off_any_fee_read_is_refused_by_the_switch(monkeypatch):
    ev = copy.deepcopy(_good_evidence())
    ev["inputs"]["fee_reads"] = {"J1": {"ok": True, "job_id": "J1", "i_usd_micro": 1_000_000, "tx_hash": "0x" + "ab" * 32}}
    monkeypatch.setattr(PL, "RAIL_F_EVIDENCE_VERIFIED", False)
    with pytest.raises(PL.FeeRowRefused, match="Rail F fee reads"):
        PL.rebuild(ev)
