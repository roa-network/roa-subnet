"""FIX-Z part 2, finding Z2-2 (RC2 audit review H3; an owner ruling with an owner ruling 'only the signed decision ends the
hold', an owner ruling): a ledger-only close (no closing record anywhere) of a Rail E part dispute a person decided is taken
ONLY as the crash seam the live settle() can leave: the plan settle() staged for THAT decision is in the Desk file and is
named by the close, and the close pays the signed decision's supplier exactly the accepted gross (award x the payer's
4000 bp part, half up), the job tax of it and the rest of the lock back. Anything else STOPS the start (no file changes).

On CANDIDATE-RELEASE-2 (an earlier candidate tree roa/economy/market.py _replay_reconcile L6829-6834 + _ledger_only_plan
L6597-6613) a matching-KIND close was adopted: with no plan at all (FIX-Y2's own 'adopted' case), with a plan named but the
whole award paid (_check_plan compares suppliers and row counts, never the units against the decision), with the job tax
left out, and - when the Desk entry was gone - _ledger_only_plan returned silently. Those four tests FAIL on fixY.
The two real cuts (PAY_ACCEPTED_PART, REFUND_WHOLE: plan staged, ledger committed, cut before the marker / outbox save)
are finished once from the kept plan and survive two restarts (keep guards: they pass on both trees).

Set-up copied from tests/_fixY2_util.py (all three files, real restarts) and tests/test_merge_fixY3_ledger_commit_seam.py
(the cut right after the ledger commit). Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json
from fractions import Fraction

import pytest

import _fixY2_util as U
import test_merge_fixI_part_decisions as I
import test_judges_v15_s1c as s1c
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S

UNPLANNED = "without the settlement plan the Desk file keeps for that decision"
NOT_SIGNED = "is not the movement the signed decision gives"


def _gross(job):
    return M._round_half_up(Fraction(job.award_units * job.accept_bp, M.BP))


def _staged_then_cut_at_the_ledger(world, monkeypatch, outcome=M.PART_PAY):
    """The person's decision is taken; settle() stages its plan in the Desk file; the process dies AT the ledger call
    (nothing moved). Returns the staged plan's hash (the Desk file's own copy)."""
    m = world.market
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "settle", s1c._die)
        patch.setattr(E.EscrowLedger, "refund", s1c._die)
        with pytest.raises(s1c.PowerCut):
            m.apply_part_decision(I._part(m, outcome, world.clock.now))
    job = m._jobs["job-1"]
    assert job.part_outcome == outcome and world.ledger.job_locked("job-1") is not None
    return job


def _staged_entry(files):
    return json.loads(files.desk.read_bytes())[M.REVIEW_DUE_KEY]["job-1"]


def test_fixZ2_2_a_named_plan_but_the_whole_award_paid_on_a_4000_bp_acceptance_stops_the_start(tmp_path, monkeypatch):
    world, files, _deadline = U.held(tmp_path)
    job = _staged_then_cut_at_the_ledger(world, monkeypatch)
    entry = _staged_entry(files)
    assert entry["phase"] == "staged" and entry[M.PERSON_DECISION_KEY]["record_sha256"] == job.part_decision_sha256
    assert job.accept_bp == 4000 and _gross(job) < job.award_units
    world.ledger.settle("job-1", job.supplier, tax_bp=world.params.job_tax_bp, gross_units=job.award_units,
                        note=f"job job-1 plan={entry['plan_sha256']}")  # names the plan, pays the WHOLE award
    text = U.refused(world, files, NOT_SIGNED)
    assert f"'gross_units': {job.award_units}" in text and f"'gross_units': {_gross(job)}" in text


def test_fixZ2_2_a_named_plan_and_the_accepted_gross_but_no_job_tax_stops_the_start(tmp_path, monkeypatch):
    world, files, _deadline = U.held(tmp_path)
    job = _staged_then_cut_at_the_ledger(world, monkeypatch)
    entry = _staged_entry(files)
    assert world.params.job_tax_bp > 0
    world.ledger.settle("job-1", job.supplier, tax_bp=0, gross_units=_gross(job),
                        note=f"job job-1 plan={entry['plan_sha256']}")
    U.refused(world, files, NOT_SIGNED)


def test_fixZ2_2_a_real_cut_whose_kept_plan_is_gone_from_the_desk_file_stops_the_start(tmp_path, monkeypatch):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_mark_terminal", s1c._die)
        patch.setattr(M.Marketplace, "_publish", s1c._die)
        with pytest.raises(s1c.PowerCut):
            m.apply_part_decision(I._part(m, M.PART_PAY, world.clock.now))
    assert world.ledger.job_locked("job-1") is None  # the ledger committed the close
    raw = json.loads(files.desk.read_bytes())
    del raw[M.REVIEW_DUE_KEY]["job-1"]  # the plan the close names is not in the Desk file any more
    files.desk.write_bytes(json.dumps(raw, sort_keys=True).encode())
    U.refused(world, files, UNPLANNED)


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixZ2_2_keep_guard_a_real_cut_right_after_the_ledger_commit_is_finished_once_from_the_kept_plan(
        tmp_path, monkeypatch, outcome):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    job = m._jobs["job-1"]
    award, supplier = job.award_units, job.supplier
    units = len(files.journal.read_bytes().split(b"\n"))
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_mark_terminal", s1c._die)  # a payment's first step after the commit
        patch.setattr(M.Marketplace, "_publish", s1c._die)  # a refund's first step after the commit
        with pytest.raises(s1c.PowerCut):
            m.apply_part_decision(I._part(m, outcome, world.clock.now))
    close = world.market._closed_entry("job-1")
    head = world.ledger.head_hash()
    assert len(files.journal.read_bytes().split(b"\n")) == units + 1  # the decision's unit only; no closing record
    world = U.boot(world, files)
    assert any("kept settlement plan matches" in note for note in world.market.replay_notes())
    world.market.tick()  # the recovery sweep writes the closing records from the kept plan
    assert world.ledger.head_hash() == head  # the ledger never moves again
    record = U.closing(world.market)
    if outcome == M.PART_PAY:
        assert record["schema"] == M.SETTLEMENT_SCHEMA and record["supplier"] == supplier
        assert record["gross_units"] == M._round_half_up(Fraction(award * 4000, M.BP)) and record["settled_utc"] == close.time
        assert world.market.status("job-1") == M.STATUS_SETTLED
    else:
        assert record["schema"] == M.REFUND_SCHEMA and record["reason"] == M.REFUND_PERSON_DECISION
        assert record["refunded_utc"] == close.time and world.market.status("job-1") == M.STATUS_REFUNDED
    closing = [item for item in world.market.journal()
               if S.parse(item).record().get("job_id") == "job-1"
               and S.parse(item).record()["schema"] in (M.SETTLEMENT_SCHEMA, M.REFUND_SCHEMA)]
    assert len(closing) == 1  # once
    world = U.restart(world, files)
    world = U.restart(world, files)
    assert world.ledger.head_hash() == head
