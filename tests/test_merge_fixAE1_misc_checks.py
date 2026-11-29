"""FIX-AE1 misc: the gate precheck refuses an empty journal copy whose Desk copy names a non-genesis journal head (K, L);
a plan whose outcome cannot be written as JSON is refused as a classification error, not a crash (review L).

Both tests FAIL on CANDIDATE-RELEASE-7. Keep guard: the genesis head with an empty journal still passes.
Set-up: the staged ordinary settle of tests/test_merge_fixAD1_recovery_stage_classified.py. Written on a host without pytest:
the test server decides.
"""

from __future__ import annotations

import pytest

import test_merge_fixAD1_recovery_stage_classified as A
from roa.economy import market as M

V15R3_RULES = True
V15R5E_RULES = True
ROA_JUDGES_OPEN_CATEGORIES = True


def test_fixae1_gate_an_empty_journal_copy_refuses_a_non_genesis_desk_head():
    # FIX-AE1c: the whole Desk file copy holds its job lanes (FIX-AB1 item 5 refuses a copy without them first)
    desk = {M.JOB_LANES_KEY: {}, M.JOURNAL_HEAD_KEY: {"units": 3, "hash": "a" * 64}}
    with pytest.raises(M.MarketError, match="empty journal copy"):
        M.gate_change_blockers({}, 2, journal=[], old_gate_bp=2, desk_file=desk)


def test_fixae1_gate_keep_guard_an_empty_journal_with_the_genesis_head_passes():
    # FIX-AE1c: the whole Desk file copy holds its job lanes (FIX-AB1 item 5 refuses a copy without them first)
    desk = {M.JOB_LANES_KEY: {}, M.JOURNAL_HEAD_KEY: {"units": 0, "hash": M.JOURNAL_GENESIS_HASH}}
    assert M.gate_change_blockers({}, 2, journal=[], old_gate_bp=2, desk_file=desk) == []


def test_fixae1_stage_class_refuses_an_outcome_that_is_not_json(tmp_path, monkeypatch):
    world, _path, _entry = A._ordinary_staged(tmp_path, monkeypatch)
    entry = {"kind": "settle", "due_utc": "2026-11-28T10:00:00Z", "payer": "escrow", "plan_sha256": "0" * 64,
             "outcome": {"kind": object()}}
    with pytest.raises(M.MarketError, match="cannot be classified"):  # RC7: a raw TypeError
        world.market._stage_class("job-p", entry)
