"""FIX-AD1: smaller market fixes of this round, each stricter than CANDIDATE-RELEASE-6.

1. apply_part_decision REOPEN: a reopen over a kept entry that names a person's decision asks the superseded-stage check
   (the held-judges REOPEN and the part pay/refund replacements already do); RC6 overwrote the entry unchecked.
2. _movement_by_live_rules: a part pay with held-pay rows, and a payee that is not a text, are malformed (held); RC6
   accepted the rows and read the missing payee as a refund.
3. gate_change_blockers: a journal copy given as units is read in its full form and chain, and the Desk copy must name a
   journal head of that copy; each Desk store must be of its own kind. RC6 answered on all of these.
(The refund pin: tests/test_merge_fixAD1_refund_pin.py; the store path spelling: tests/test_merge_fixAD1_answer_store.py.)

Set-ups: tests/test_merge_fixAA2_superseded_stage.py, tests/test_merge_fixI_part_decisions.py,
tests/test_merge_fixAB1_gate_precheck.py (defs worlds, no module flags). Every test except the keep guards FAILS on RC6.
Throwaway keys only. Written on a host without pytest: the test server decides.
"""

from __future__ import annotations

import pytest

import test_merge_fixAA2_superseded_stage as AS
import test_merge_fixAB1_gate_precheck as GP
import test_merge_fixI_part_decisions as I
from roa.economy import market as M

MALFORMED = "not in its form"


# ------------------------------------------------------------------ 1. a part REOPEN over a foreign staged plan

def test_fixAD1_a_part_reopen_over_a_stage_of_a_decision_never_replaced_is_refused(tmp_path, monkeypatch):
    world, _path, d1 = AS._part_staged_then_lapsed(tmp_path, monkeypatch, M.PART_PAY)
    m = world.market
    m._review_due["job-1"][M.PERSON_DECISION_KEY]["record_sha256"] = "ab" * 32  # names a record that was never replaced
    before = dict(m._review_due["job-1"])
    with pytest.raises(M.MarketError, match="neither the one in force nor the lapsed one"):  # RC6: taken, entry rewritten
        m.apply_part_decision(I._part(m, M.PART_REOPEN, world.clock.now, **{M.HOLD_REPLACES_KEY: d1["payload_sha256"]}))
    assert m._review_due["job-1"] == before and m._jobs["job-1"].part_decision_sha256 == d1["payload_sha256"]


def test_fixAD1_keep_guard_a_part_reopen_replacing_the_lapsed_staged_decision_is_taken(tmp_path, monkeypatch):
    world, path, d1 = AS._part_staged_then_lapsed(tmp_path, monkeypatch, M.PART_PAY)
    m = world.market
    m.apply_part_decision(I._part(m, M.PART_REOPEN, world.clock.now, **{M.HOLD_REPLACES_KEY: d1["payload_sha256"]}))
    assert m.status("job-1") == M.STATUS_REVIEW
    assert AS._no_stale_stage(AS._entry(path, "job-1"), d1["payload_sha256"])


# ------------------------------------------------------------------ 2. the live rules of a recovery movement

def _facts(**over):
    facts = {"supplier": "supplier-address", "award_units": 1000, "accept_bp": 4000, "quality_bp": 0,
             "demand_class": "payer", "split": False, "verdict_missing": True, "gate_bp": 5000, "tax_bp": None,
             "pay_payouts": None, "customer_part_bp": 4000, "verdict_sha256": None, "verdict_utc": None,
             "verdict_recovered": False, "verdict_notice_utc": None}
    facts.update(over)
    return facts


def _market():
    world, _deadline = I._held()
    return world.market


def test_fixAD1_a_part_pay_with_held_pay_rows_is_not_a_part_pay():
    m = _market()
    tax = int(m._params.job_tax_bp)
    binding, hold = {"outcome": M.PART_PAY}, {"customer_part_bp": 4000}
    moved, why = m._movement_by_live_rules(binding, _facts(tax_bp=tax), hold)
    assert why is None and moved["kind"] == "settle"  # keep guard: the plain part pay
    moved, why = m._movement_by_live_rules(binding, _facts(tax_bp=tax, pay_payouts=[["x", 400]]), hold)
    assert moved is None and why is not None  # RC6: accepted (the rows were ignored)


def test_fixAD1_a_part_pay_with_no_text_payee_is_malformed_not_a_refund():
    m = _market()
    tax = int(m._params.job_tax_bp)
    moved, why = m._movement_by_live_rules({"outcome": M.PART_PAY}, _facts(tax_bp=tax, supplier=None),
                                           {"customer_part_bp": 4000})
    assert moved is None and why is not None and "malformed" in why  # RC6: ({"kind": "refund"}, None)


# ------------------------------------------------------------------ 3. the gate pre-check reads units in full

def _units(journal):
    body = {"schema": M.JOURNAL_UNIT_SCHEMA, "seq": 1, "prev": M.JOURNAL_GENESIS_HASH, "records": list(journal)}
    digest = M.hash_canonical(body)
    return [dict(body, hash=digest)], digest


def test_fixAD1_gate_precheck_keep_guard_a_whole_unit_copy_with_its_desk_head_answers():
    m = GP._open_review_plan()
    units, digest = _units(m.journal())
    desk = dict(GP._desk(m), **{M.JOURNAL_HEAD_KEY: {"units": 1, "hash": digest}})
    assert M.gate_change_blockers(m._job_lanes, 6000, journal=units, old_gate_bp=5000, desk_file=desk) == ["job-1"]


def test_fixAD1_gate_precheck_refuses_a_unit_copy_without_a_desk_head_of_the_same_moment():
    m = GP._open_review_plan()
    units, digest = _units(m.journal())
    for desk in (GP._desk(m), dict(GP._desk(m), **{M.JOURNAL_HEAD_KEY: {"units": 2, "hash": digest}})):
        with pytest.raises(M.MarketError, match=MALFORMED):  # RC6: answered ['job-1']
            M.gate_change_blockers(m._job_lanes, 6000, journal=units, old_gate_bp=5000, desk_file=desk)


def test_fixAD1_gate_precheck_refuses_a_unit_with_another_hash():
    m = GP._open_review_plan()
    units, _digest = _units(m.journal())
    units[0]["hash"] = "1" * 64
    desk = dict(GP._desk(m), **{M.JOURNAL_HEAD_KEY: {"units": 1, "hash": "1" * 64}})
    with pytest.raises(M.MarketError, match=MALFORMED):  # RC6: answered (only schema and records were looked at)
        M.gate_change_blockers(m._job_lanes, 6000, journal=units, old_gate_bp=5000, desk_file=desk)


def test_fixAD1_gate_precheck_refuses_a_desk_store_entry_of_another_kind():
    m = GP._open_review_plan()
    desk = dict(GP._desk(m), **{M.LOCK_DUE_KEY: {"job-9": "not an entry"}})
    with pytest.raises(M.MarketError, match=MALFORMED):  # RC6: the text was walked as 'no marks'
        M.gate_change_blockers(m._job_lanes, 6000, journal=m.journal(), old_gate_bp=5000, desk_file=desk)


