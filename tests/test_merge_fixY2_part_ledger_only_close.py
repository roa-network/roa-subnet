"""FIX-Y part 2, finding 6 (rel1 audits 1 review M / 6 review M; an owner ruling with an owner ruling): no
replay ends a HELD part-acceptance dispute, or a person's part decision, from the escrow ledger alone. The live exits of
a Rail E part dispute are a judges' verdict (journaled before any money moves), the hold (nothing moves) and the
person's signed part decision; a ledger that closed such a job with no closing record anywhere was written by no live
path, and one that closed a decided job with the other kind of entry contradicts the signed decision: the start STOPS.

The ledger-only closure is played as in test_judges_v15r5e (M3): the escrow ledger alone closes the job and its FILE
takes the entry; the Desk file and the journal take nothing.

Written to FAIL on the frozen tree (merged/roa/economy/market.py L6437-6457: the ledger-only guards asked the
held-judges hold and hold_outcome only): there the start adopted every one of these closures as SETTLED / REFUNDED with
a note. The two matching cases (a real crash right after the ledger moved) are adopted on both trees (kept as guards).
NOT run on the writing host: the test server decides.

FIX-Z2-2 (RC2 audit review H3; STRICTER, backup fixZ/fixZ2-backup/tests/): the two 'matching' cases above were NOT a real
crash - the closure is made by hand with no staged plan (the PAY one even pays the whole award on a 4000 bp acceptance).
A matching-kind ledger-only close of a part decision now needs the plan settle() staged for that decision (named by
the close) and the signed decision's supplier and accepted gross: these two now STOP. The real crash seam (a 4000 bp
acceptance, plan staged, ledger committed, cut before the marker) is in tests/test_merge_fixZ2_part_ledger_only_signed.py.
"""

from __future__ import annotations

import pytest

import _fixY2_util as U
import test_defs_j1_j7 as J
import test_merge_fixI_part_decisions as I
from roa.economy import escrow as E
from roa.economy import market as M

AGAINST_DECISION = "no replay ends a decided job against its signed decision"


def _ledger_close(world, files, closure):
    job = world.market._jobs["job-1"]
    if closure == "settle":
        world.ledger.settle("job-1", job.supplier, tax_bp=0, gross_units=job.award_units, note="ledger only")
    else:
        world.ledger.refund("job-1", note="ledger only")
    U.save_ledger(world, files)


@pytest.mark.parametrize("closure", ["settle", "refund"])
def test_merge_fixY2_f6_a_ledger_only_closure_of_a_held_part_dispute_stops_the_start(tmp_path, closure):
    world, files, deadline = U.held(tmp_path)
    world.clock.now = M.add_hours(deadline, 1)
    _ledger_close(world, files, closure)
    text = U.refused(world, files, "part-acceptance dispute HELD for a person")
    assert "only a signed part decision ends it" in text


@pytest.mark.parametrize("closure", ["settle", "refund"])
def test_merge_fixY2_f6_a_ledger_only_closure_of_a_part_dispute_before_its_deadline_stops_the_start(tmp_path, closure):
    world, files = U.durable_world(tmp_path)
    J._delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))  # in review, no mark, not yet held
    _ledger_close(world, files, closure)
    U.refused(world, files, "closed a part-acceptance dispute in review")


def test_merge_fixY2_f6_a_reopened_part_dispute_is_not_closed_from_the_ledger_before_a_fresh_verdict(tmp_path):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    m.apply_part_decision(I._part(m, M.PART_REOPEN, world.clock.now))
    assert m.status("job-1") == M.STATUS_REVIEW
    _ledger_close(world, files, "settle")
    U.refused(world, files, "closed a part-acceptance dispute in review")


@pytest.mark.parametrize("decided, closure, adopted", [(M.PART_PAY, "refund", False), (M.PART_REFUND, "settle", False),
                                                        (M.PART_PAY, "settle", True), (M.PART_REFUND, "refund", True)])
def test_merge_fixY2_f6_a_ledger_only_closure_of_a_part_decision_must_be_the_closure_the_person_signed(
        tmp_path, monkeypatch, decided, closure, adopted):
    world, files, _deadline = U.held(tmp_path)
    I._unused_pay(monkeypatch, world, decided)  # the decision is in force; its settle failed (nothing moved)
    _ledger_close(world, files, closure)
    if adopted:
        # FIX-Z2-2 (RC2 audit review H3): the right kind is not enough - no plan was staged for the decision and the close
        # names none (the PAY close even pays the whole award on a 4000 bp acceptance): the start STOPS, no file changes
        text = U.refused(world, files, "without the settlement plan the Desk file keeps for that decision")
        assert "a person must review" in text
    else:
        text = U.refused(world, files, AGAINST_DECISION)
        assert ("paid its accepted part" in text) == (decided == M.PART_PAY)
        assert f"with a {E.KIND_REFUND if closure == 'refund' else E.KIND_SETTLE} entry" in text
