"""FIX-Y part 2, finding 3 (rel1 audits 4 review H / 6 review H; an owner ruling): the acceptance time of
every person's PART-dispute decision (PART_ACCEPTED_KEY) stays in the Desk file through the close, the saves after the
outbox confirmation and the age pruning - as the held-judges decision's acceptance time (HOLD_ACCEPTED_KEY) does - and a
part decision that REPLACES its lapsed one (replaces_sha256) is replayed.

Written to FAIL on the frozen tree (merged/roa/economy/market.py):
- _write_desk_file (L3803) kept a lane only for appeal_open / HOLD_ACCEPTED_KEY: REFUND_WHOLE sets REFUNDED before its
  terminal save, a PAY_ACCEPTED_PART settle is pruned at the next save, so the next start STOPPED at the decision
  record ('the Desk file holds no acceptance time of this part-dispute decision');
- _replay_one (L6639) admitted replaces_sha256 only for HOLD_DECISION_SCHEMA: a part replacement STOPPED every start on
  its field set.
Real files and real restarts (_fixY2_util). NOT run on the writing host (no pytest): the test server decides.
"""

from __future__ import annotations

import pytest

import _fixY2_util as U
import test_merge_fixI_part_decisions as I
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.economy import signed as S

FINAL = {M.PART_PAY: M.STATUS_SETTLED, M.PART_REFUND: M.STATUS_REFUNDED}


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_merge_fixY2_f3_a_part_decisions_acceptance_time_survives_close_confirmation_age_and_two_restarts(tmp_path, outcome):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    signed = m.apply_part_decision(I._part(m, outcome, world.clock.now))  # settled at once
    assert m.status("job-1") == FINAL[outcome]
    m.drain_outbox(lambda item: True)  # the confirmation save
    m._save_desk_counts()  # and one more save after the close
    kept = files.part_accepted()
    assert kept is not None and signed["payload_sha256"] in kept  # frozen tree: pruned with the finished job
    world = U.restart(world, files)
    assert world.market.status("job-1") == FINAL[outcome]
    # age pruning: 41 days later (DESK_COUNTER_KEEP_DAYS = 40) a save still keeps it
    world.clock.now = M.add_hours(world.clock.now, 41 * 24)
    world.market.tick()
    world.market._save_desk_counts()
    assert signed["payload_sha256"] in (files.part_accepted() or {})
    world = U.restart(world, files)
    assert world.market.status("job-1") == FINAL[outcome]


def test_merge_fixY2_f3_a_reopen_then_a_second_hold_refunded_replays_both_decisions(tmp_path):
    world, files, deadline = U.held(tmp_path)
    m = world.market
    world.clock.now = M.add_hours(deadline, 1)
    reopened_at = world.clock.now
    first = m.apply_part_decision(I._part(m, M.PART_REOPEN, reopened_at))
    world = U.restart(world, files)
    assert world.market.status("job-1") == M.STATUS_REVIEW
    world.clock.now = M.add_hours(reopened_at, DEF.REVIEW_DUE_HOURS)  # no verdict by the NEW deadline: held again
    world.market.tick()
    m = world.market
    assert "job-1" in [row["job_id"] for row in m.part_disputes_held()]
    second = m.apply_part_decision(I._part(m, M.PART_REFUND, world.clock.now))
    assert m.status("job-1") == M.STATUS_REFUNDED
    m._save_desk_counts()
    kept = files.part_accepted() or {}
    assert first["payload_sha256"] in kept and second["payload_sha256"] in kept
    world = U.restart(world, files)
    assert world.market.status("job-1") == M.STATUS_REFUNDED
    world = U.restart(world, files)
    assert world.market.status("job-1") == M.STATUS_REFUNDED


def test_merge_fixY2_f3_the_one_replacement_of_a_lapsed_part_decision_is_replayed(tmp_path, monkeypatch):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    first, decided = I._unused_pay(monkeypatch, world, M.PART_PAY)  # in force, unused (its settle failed)
    world = U.restart(world, files)  # an unused decision replays on both trees
    m = world.market
    world.clock.now = M.add_hours(decided, 72)  # lapsed unused
    m.tick()
    second = m.apply_part_decision(I._part(m, M.PART_REFUND, world.clock.now,
                                           **{M.HOLD_REPLACES_KEY: first["payload_sha256"]}))
    assert m.status("job-1") == M.STATUS_REFUNDED
    assert M.HOLD_REPLACES_KEY in S.parse(second).record()
    world = U.restart(world, files)  # frozen tree: STOP on the replacement's field set (and on the pruned lane)
    assert world.market.status("job-1") == M.STATUS_REFUNDED
    assert world.market._jobs["job-1"].part_replaced == [first["payload_sha256"]]
    world = U.restart(world, files)
    assert world.market.status("job-1") == M.STATUS_REFUNDED
