"""FIX-AA part 2, item 2 (RC3 audit review H-1; an owner ruling 'restart must match live'; judges v15 S1b 'every
step the live market takes has its record'): a SEEDED task with drawn co-deliveries (job.co not empty: _splits() is
True) whose accepted share ends at 0 is refunded by the live _settle_seeded_split under reason 'refused' (accept_bp == 0
branch, 'the requester's refusal stands'). The refund replay of CANDIDATE-RELEASE-3 (an earlier candidate tree
roa/economy/market.py _replay_one REFUND_SCHEMA, `elif reason == REFUND_REFUSED: _need(... and not split ...)`) refused
that very record, so EVERY START after such a refund STOPPED. Its 'none-passed' branch did not ask for an accepted share,
so a 'none-passed' refund of a split job whose share was 0 (a reason the live path never writes for it) was taken.

Routes covered, each followed by two real restarts (all three files): the requester's refusal + the review timeout
(FIX-Z2-4 roa.review-timeout/1); a part acceptance + a review mark BELOW the gate + the review timeout (a below-gate
dispute); a failed Q2 appeal (2 of 5 upheld) then settle(); the ledger-only close of the refusal (cut right after the
ledger commit; the recovery sweep writes the refund record with _settle_refund_reason). And: the live record's reason
swapped to 'none-passed' on a split job with share 0 -> the next start STOPS.

Every test FAILS on fixZ (the first restart STOPS, or the swapped reason is adopted).
Set-up copied from tests/test_merge_fixZ2_seeded_review_timeout.py (_split) + tests/_fixY2_util.py. Written on a host
without pytest: NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import pytest

import _fixY2_util as U
import test_defs_j1_j7 as J
import test_judges_v15_s1c as s1c
from _eco_util import H
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.economy import signed as S


def _refunds(market, job_id="seed-1"):
    return [S.parse(item).record() for item in market.journal()
            if S.parse(item).record().get("job_id") == job_id
            and S.parse(item).record()["schema"] == M.REFUND_SCHEMA]


def _codelivered(world):
    """seed-1: three bidders, the lead delivers, one drawn co-supplier delivers and is marked (job.co not empty)."""
    job, others = J._seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.seed_coverdict("seed-1", world.addr(others[0]), 9000, H)
    assert world.market._jobs["seed-1"].co and world.market._splits(world.market._jobs["seed-1"])
    return job


def _refusal_marked(world):
    _codelivered(world)
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))  # the requester refuses: review
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # the panel's ordinary mark: the appeal window opens


def _part_below_gate(world):
    _codelivered(world)
    world.market.accept(world.acceptance("requester", "seed-1", 5000, criterion=2))  # a part: a dispute, review
    world.market.verdict("seed-1", world.params.quality_gate_bp - 1, M.METHOD_JUDGES, H)  # mark BELOW the gate


def _at_review_due(world):
    job = world.market._jobs["seed-1"]
    assert job.status == M.STATUS_REVIEW and job.review_mark_bp is not None
    world.clock.now = M.add_hours(job.review_utc, DEF.REVIEW_DUE_HOURS)


def _two_restarts(world, files):
    head, settled = world.ledger.head_hash(), world.market.settled_jobs()
    world = U.restart(world, files)  # fixZ: STOPPED here ('only a refused delivery is refunded this way')
    world = U.restart(world, files)
    assert world.ledger.head_hash() == head and world.market.settled_jobs() == settled
    assert world.market.status("seed-1") == M.STATUS_REFUNDED
    return world


@pytest.mark.parametrize("steps", [_refusal_marked, _part_below_gate])
def test_fixAA2_2_a_split_task_timed_out_at_share_0_is_refunded_refused_and_every_restart_agrees(tmp_path, steps):
    world, files = U.durable_world(tmp_path)
    steps(world)
    _at_review_due(world)
    assert "seed-1" in world.market.tick()["overdue"]
    job = world.market._jobs["seed-1"]
    assert job.accept_bp == 0 and world.market._splits(job)
    assert world.market.status("seed-1") == M.STATUS_REFUNDED and world.ledger.job_locked("seed-1") is None
    (refund,) = _refunds(world.market)
    assert refund["reason"] == M.REFUND_REFUSED  # the live split path's reason for a share of 0
    assert world.market._settle_refund_reason(job) == M.REFUND_REFUSED  # the finisher's answer is the same
    _two_restarts(world, files)


def test_fixAA2_2_a_split_task_whose_q2_appeal_failed_is_refunded_refused_and_every_restart_agrees(tmp_path):
    world, files = U.durable_world(tmp_path)
    _refusal_marked(world)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **J._ap(world, "seed-1", J._appeal(2)))  # 2 of 5: fails
    assert world.market.settle("seed-1") is None and world.market.settled_jobs() == []
    job = world.market._jobs["seed-1"]
    assert job.accept_bp == 0 and world.market._splits(job)
    (refund,) = _refunds(world.market)
    assert refund["reason"] == M.REFUND_REFUSED
    _two_restarts(world, files)


def test_fixAA2_2_a_ledger_only_close_of_a_split_refusal_is_finished_refused_once_and_every_restart_agrees(
        tmp_path, monkeypatch):
    world, files = U.durable_world(tmp_path)
    _refusal_marked(world)
    _at_review_due(world)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_publish", s1c._die)  # a refund's first write after the ledger commit
        with pytest.raises(s1c.PowerCut):
            world.market.tick()
    assert world.ledger.job_locked("seed-1") is None  # the ledger committed the refund
    U.save_ledger(world, files)
    head = world.ledger.head_hash()
    world = U.boot(world, files)
    assert _refunds(world.market) == []  # the journal holds no refund record yet
    world.market.tick()  # the recovery sweep finishes the close from the kept plan (_finish_ledger_only_close)
    assert world.ledger.head_hash() == head  # the ledger never moves again
    assert world.market.status("seed-1") == M.STATUS_REFUNDED
    (refund,) = _refunds(world.market)
    assert refund["reason"] == M.REFUND_REFUSED
    _two_restarts(world, files)


def test_fixAA2_2_a_none_passed_refund_of_a_split_task_with_share_0_stops_the_start(tmp_path, monkeypatch):
    """The 'none-passed' reason is the live one only for a split job WITH an accepted share: a journal that gives it to a
    share-0 split refund (the live path wrote 'refused') is not what live did -> STOP (fixZ adopted it)."""
    world, files = U.durable_world(tmp_path)
    _refusal_marked(world)
    _at_review_due(world)
    real = M.Marketplace._close_refunded

    def swapped(self, job_id, job, reason, *args, **kwargs):
        if job_id == "seed-1" and reason == M.REFUND_REFUSED:
            reason = M.REFUND_NONE_PASSED
        return real(self, job_id, job, reason, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_close_refunded", swapped)
        assert "seed-1" in world.market.tick()["overdue"]
    (refund,) = _refunds(world.market)
    assert refund["reason"] == M.REFUND_NONE_PASSED
    U.refused(world, files, "accepted share")  # fixZ: started (split and no payout: taken)
