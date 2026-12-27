"""FIX-Y part 2, finding 7 (rel1 audit 6 review H; an owner ruling; DEFS J2 "the Treasury pays a
seeded result only at or above the gate"): a SEEDED task held in a Rail E part-acceptance dispute (the requester
accepted a part; no panel mark of the lead by the decision deadline) has no passing result, so its hold takes REOPEN
ONLY - as the held-judges decision on a seeded task with no passing result. PAY_ACCEPTED_PART (Treasury seed funds to
an unmarked result) and REFUND_WHOLE (Treasury money moved without a fresh verdict) are refused and nothing changes;
REOPEN is taken. The rule is _check_part_decision's, the one function live and at replay; settle() also refuses a
pay/refund part decision on a seeded task should one ever stand (defence in depth).

Written to FAIL on the frozen tree (merged/roa/economy/market.py L5168: _check_part_decision took all three outcomes on
a seeded task; PAY_ACCEPTED_PART then paid the lead from the Treasury's seed budget with verdict_missing, no mark).
NOT run on the writing host: the test server decides.
"""

from __future__ import annotations

import pytest

import test_defs_j1_j7 as J
import test_merge_fixI_part_decisions as I
from _eco_util import H, make_world
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M

REOPEN_ONLY = M.HOLD_REOPEN_ONLY


def _seeded_part_held():
    """seed-1: a seeded task (Treasury seed money, judges-checked), delivered by cy; the requester accepts a PART (4000
    bp, criterion 3); no panel mark by the judges' decision deadline: HELD for a person. The clock stands AT it."""
    world = make_world()
    world.market = I._market(world)
    J._seed_delivered(world)
    world.market.accept(world.acceptance("requester", "seed-1", 4000, criterion=3))
    job = world.market._jobs["seed-1"]
    assert job.status == M.STATUS_REVIEW and job.customer_part_bp == 4000 and job.review_mark_bp is None
    deadline = M.add_hours(job.review_utc, DEF.REVIEW_DUE_HOURS)
    world.clock.now = deadline
    world.market.tick()
    assert "seed-1" in [row["job_id"] for row in world.market.part_disputes_held()]
    return world


def _seed(world):
    return world.ledger.balance(E.TREASURY_SEED, "TAO")


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_merge_fixY2_f7_a_seeded_part_hold_refuses_pay_and_refund_and_moves_no_treasury_money(outcome):
    world = _seeded_part_held()
    m = world.market
    balances, seed, units = J._balances(world), _seed(world), len(m.journal())
    with pytest.raises(M.MarketError, match=REOPEN_ONLY) as caught:
        m.apply_part_decision(I._part(m, outcome, world.clock.now, job_id="seed-1"))
    assert not isinstance(caught.value, M.MarketStopped) and "#10868" in str(caught.value)
    assert J._balances(world) == balances and _seed(world) == seed and len(m.journal()) == units
    job = m._jobs["seed-1"]
    assert job.part_outcome is None and job.status == M.STATUS_REVIEW and m.settled_jobs() == []
    assert "seed-1" in [row["job_id"] for row in m.part_disputes_held()]  # still held; nothing used up
    assert M.PART_ACCEPTED_KEY not in (m._job_lanes.get("seed-1") or {})
    assert world.ledger.job_locked("seed-1") is not None


def test_merge_fixY2_f7_a_seeded_part_hold_takes_reopen(tmp_path):
    world = _seeded_part_held()
    m = world.market
    balances = J._balances(world)
    m.apply_part_decision(I._part(m, M.PART_REOPEN, world.clock.now, job_id="seed-1"))
    job = m._jobs["seed-1"]
    assert job.status == M.STATUS_REVIEW and job.review_utc == world.clock.now and J._balances(world) == balances


def test_merge_fixY2_f7_settle_refuses_a_pay_part_decision_standing_on_a_seeded_task():
    """Defence in depth: a pay decision put on the job without the decision checks (as a journal written without the
    rule would replay it on the frozen tree) moves no Treasury money at settle()."""
    world = _seeded_part_held()
    m = world.market
    job = m._jobs["seed-1"]
    now = world.clock.now
    m._part_take(job, {"outcome": M.PART_PAY}, now, now, H)  # bypasses _check_part_decision on purpose
    assert job.status == M.STATUS_ACCEPTED and job.part_outcome == M.PART_PAY
    balances, seed = J._balances(world), _seed(world)
    with pytest.raises(M.MarketError, match=REOPEN_ONLY):
        m.settle("seed-1")
    assert J._balances(world) == balances and _seed(world) == seed and m.settled_jobs() == []
