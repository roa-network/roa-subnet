"""FIX-Z part 2, finding Z2-4 (RC2 audit review H5; DEFS fix4 review M2 'appeal timeout: the refusal stands, the requester's
own part only'; judges v15 S1b 'every step the live market takes has its record'; an owner ruling 'restart must
match live').

A SEEDED task in review gets the review panel's ordinary mark with its 24 h appeal window open (appeal_pending: the job
stays in review). At the review due time, with no upheld appeal, the sweep (_close_overdue_one) settles the requester's
own part at that mark. On CANDIDATE-RELEASE-2 (an earlier candidate tree roa/economy/market.py L9624-9644) the sweep turned
the job ACCEPTED in memory only and settled: the journal held the mark (replay: still in review) and then the
settlement / refund record, which replay takes only on an ACCEPTED job (L7590 'not ready to settle (never while in
review...)') - so the NEXT START STOPPED. Now the sweep journals a Desk-signed roa.review-timeout/1 record FIRST (the
transition, one shared function live and at replay), then settle() moves the money; a failed settle leaves the job
ACCEPTED (as the journal says) and the next tick settles it.

Cases (all three files, real restarts; set-up copied from tests/_fixY2_util.py + test_defs_j1_j7 seeded helpers):
refusal + mark (refund), part acceptance + mark (the requester's part paid), drawn results (split), a seeded part hold
REOPENED by the person + a fresh mark + timeout; cuts: AT the timeout unit, after it before the ledger, a failed settle.
Every test FAILS on fixY (the restart STOPS, or no timeout record exists / the job was put back to review).
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import pytest

import _fixY2_util as U
import test_defs_j1_j7 as J
import test_merge_fixI_part_decisions as I
import test_judges_v15_s1c as s1c
from _eco_util import H
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S

CLOSING = (M.SETTLEMENT_SCHEMA, M.REFUND_SCHEMA)


def _rows(market, job_id="seed-1"):
    """(schema, record) of the task's own records and its drawn results' records, in journal order."""
    out = []
    for item in market.journal():
        record = S.parse(item).record()
        named = str(record.get("job_id"))
        if named == job_id or named.startswith(job_id + "/draw-"):
            out.append((record["schema"], record))
    return out


def _timeouts(market, job_id="seed-1"):
    return [record for schema, record in _rows(market, job_id) if schema == M.REVIEW_TIMEOUT_SCHEMA]


def _refused(world):
    J._seed_refused(world)  # the delivery marked, then the requester refuses (0): review
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # the panel's ordinary mark: appeal window open


def _part(world):
    J._seed_delivered(world)
    world.market.accept(world.acceptance("requester", "seed-1", 4000, criterion=3))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)


def _split(world):
    _job, others = J._seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.seed_coverdict("seed-1", world.addr(others[0]), 9000, H)
    world.market.accept(world.acceptance("requester", "seed-1", 5000, criterion=2))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)


def _reopened(world):
    """A seeded part hold (an owner ruling QA) that the person REOPENS (an owner ruling: reopen only), then a fresh panel mark."""
    J._seed_delivered(world)
    world.market.accept(world.acceptance("requester", "seed-1", 4000, criterion=3))
    world.clock.now = M.add_hours(world.market._jobs["seed-1"].review_utc, DEF.REVIEW_DUE_HOURS)
    world.market.tick()
    assert "seed-1" in [row["job_id"] for row in world.market.part_disputes_held()]
    world.market.apply_part_decision(I._part(world.market, M.PART_REOPEN, world.clock.now, job_id="seed-1"))
    assert world.market.status("seed-1") == M.STATUS_REVIEW
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)


def _marked(tmp_path, steps):
    world, files = U.durable_world(tmp_path)
    steps(world)
    job = world.market._jobs["seed-1"]
    assert job.status == M.STATUS_REVIEW and job.review_mark_bp is not None  # the appeal window is open
    world.clock.now = M.add_hours(job.review_utc, DEF.REVIEW_DUE_HOURS)  # the review due time
    return world, files


@pytest.mark.parametrize("steps, closed", [(_refused, M.STATUS_REFUNDED), (_part, M.STATUS_SETTLED),
                                           (_split, M.STATUS_SETTLED), (_reopened, M.STATUS_SETTLED)])
def test_fixZ2_4_a_seeded_review_timeout_is_journaled_before_its_money_and_two_restarts_reach_the_same_state(
        tmp_path, steps, closed):
    world, files = _marked(tmp_path, steps)
    job = world.market._jobs["seed-1"]
    mark, proof, part = job.review_mark_bp, job.review_mark_proof, job.customer_part_bp
    assert "seed-1" in world.market.tick()["overdue"]
    assert world.market.status("seed-1") == closed and world.ledger.job_locked("seed-1") is None
    (timeout,) = _timeouts(world.market)
    share = M.BP if mark >= world.params.quality_gate_bp else 0
    assert (timeout["quality_bp"], timeout["proof_sha256"], timeout["accept_bp"]) == (mark, proof, min(share, part))
    assert timeout["timeout_utc"] == world.clock.now and timeout["validator"] == world.market.desk_address
    schemas = [schema for schema, _record in _rows(world.market)]
    first_close = next(i for i, schema in enumerate(schemas) if schema in CLOSING)
    assert schemas.index(M.REVIEW_TIMEOUT_SCHEMA) < first_close  # the transition is in the journal BEFORE the money
    job = world.market._jobs["seed-1"]
    assert job.review_timeout_utc == world.clock.now and job.appeal_upheld is False and job.share_how == DEF.HOW_DISPUTE
    head, settled = world.ledger.head_hash(), world.market.settled_jobs()
    world = U.restart(world, files)  # fixY: STOPPED here (its settlement / refund record on a job still in review)
    world = U.restart(world, files)
    assert world.ledger.head_hash() == head and world.market.settled_jobs() == settled
    assert world.market._jobs["seed-1"].review_timeout_utc == timeout["timeout_utc"]


def test_fixZ2_4_a_cut_at_the_timeout_unit_moves_nothing_and_the_next_start_times_the_review_out_once(tmp_path, monkeypatch):
    world, files = _marked(tmp_path, _part)
    before = files.read()
    real_append = M.Marketplace._journal_append

    def die_at_the_timeout(self, records):
        if any(S.parse(dict(item)).record().get("schema") == M.REVIEW_TIMEOUT_SCHEMA for item in records):
            raise s1c.PowerCut()
        return real_append(self, records)

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_journal_append", die_at_the_timeout)
        with pytest.raises(s1c.PowerCut):  # fixY: no timeout unit is ever written (no cut)
            world.market.tick()
    assert files.read()[0] == before[0] and files.read()[2] == before[2]  # no money moved, no unit written
    world = U.boot(world, files)
    assert world.market.status("seed-1") == M.STATUS_REVIEW and world.ledger.job_locked("seed-1") is not None
    assert "seed-1" in world.market.tick()["overdue"]
    assert world.market.status("seed-1") == M.STATUS_SETTLED and len(_timeouts(world.market)) == 1
    world = U.restart(world, files)
    world = U.restart(world, files)
    assert len(_timeouts(world.market)) == 1


def test_fixZ2_4_a_cut_after_the_timeout_unit_before_the_ledger_is_settled_by_the_next_start_once(tmp_path, monkeypatch):
    world, files = _marked(tmp_path, _part)
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "settle", s1c._die)
        patch.setattr(E.EscrowLedger, "refund", s1c._die)
        with pytest.raises(s1c.PowerCut):
            world.market.tick()
    assert world.ledger.job_locked("seed-1") is not None
    world = U.boot(world, files)
    job = world.market._jobs["seed-1"]
    assert job.status == M.STATUS_ACCEPTED and job.review_timeout_utc is not None  # the journal's state
    assert world.ledger.job_locked("seed-1") is not None
    assert "seed-1" in world.market.tick()["overdue"]  # settled now, by the timeout already in the journal
    assert world.market.status("seed-1") == M.STATUS_SETTLED and world.ledger.job_locked("seed-1") is None
    assert len(_timeouts(world.market)) == 1
    assert len([1 for schema, _r in _rows(world.market) if schema == M.SETTLEMENT_SCHEMA]) == 1
    world = U.restart(world, files)  # fixY: STOPPED (settlement on a job its replay leaves in review)
    world = U.restart(world, files)


def test_fixZ2_4_a_failed_settle_after_the_timeout_keeps_the_job_accepted_and_the_next_tick_settles_it_once(
        tmp_path, monkeypatch):
    world, files = _marked(tmp_path, _part)

    def transient(self, job_id):
        raise RuntimeError("transient settle fault (test)")

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "settle", transient)
        assert world.market.tick()["overdue"] == []
    job = world.market._jobs["seed-1"]
    assert job.status == M.STATUS_ACCEPTED  # fixY: put back to REVIEW (in memory only)
    assert len(_timeouts(world.market)) == 1 and world.ledger.job_locked("seed-1") is not None
    assert any(job_id == "seed-1" for job_id, _utc, _error in world.market.overdue_errors())
    assert "seed-1" in world.market.tick()["overdue"]
    assert world.market.status("seed-1") == M.STATUS_SETTLED and len(_timeouts(world.market)) == 1
    world = U.restart(world, files)
    world = U.restart(world, files)
