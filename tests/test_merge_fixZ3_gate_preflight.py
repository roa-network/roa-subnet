"""FIX-Z part 3, finding Z3-2 (RC2 audit review M 'run the preflight against all three stores under both settings', review M7,
review L1; an owner ruling 'a preflight lists every job that would block a gate change and the old setting stays
until those jobs close'): gate_change_blockers must also see the ordinary journal settlements / credits and the open Desk
plans whose marks a gate change would judge differently, not only the kept pay-plan gates; and it refuses to run on the
job lanes alone.

FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): there gate_change_blockers(job_lanes, new_gate_bp) takes no
journal / old gate / Desk file (TypeError on the keywords), returns [] for a settled job marked 5500 when the gate moves
5000 -> 6000 (its credit would change and replay recalculates it, an owner ruling), and answers the lanes alone.
Set-up copied from tests/test_defs_j1_j7.py (_delivered / _plain_accepted: defs in-memory world) and
tests/test_judges_v15r5t.py test C (the kept-plan cases). Written on a host without pytest: NOT run here.
"""

from __future__ import annotations

import pytest

import test_defs_j1_j7 as J
from _eco_util import H, make_world
from roa.economy import market as M


def _settled_at(world, mark, job_id="job-p"):
    J._delivered(world, job_id=job_id)
    world.market.accept(world.acceptance("ann", job_id))
    world.market.verdict(job_id, mark, M.METHOD_JUDGES, H)
    assert world.market.settle(job_id) is not None
    assert world.market.status(job_id) == M.STATUS_SETTLED


def _blockers(m, new_gate, **over):
    desk = {M.JOB_LANES_KEY: m._job_lanes, M.REVIEW_DUE_KEY: m._review_due, M.LOCK_DUE_KEY: m._lock_due,
            M.PENDING_KEY: m._pending, M.TERMINAL_KEY: m._terminal}
    kw = dict(journal=m.journal(), old_gate_bp=m._params.quality_gate_bp, desk_file=desk)
    kw.update(over)
    return M.gate_change_blockers(m._job_lanes, new_gate, **kw)


def test_fixZ3_2_the_lanes_alone_are_refused():
    with pytest.raises(M.MarketError, match="ALL THREE stores"):
        M.gate_change_blockers({}, 6000)
    with pytest.raises(M.MarketError, match="ALL THREE stores"):
        M.gate_change_blockers({}, 6000, journal=[])  # no old gate: the band cannot be known
    # FIX-AB1 item 5 (CHANGED BY DESIGN, stricter; RC4 audits review M1, review M, review M2): the Desk file copy is required too
    with pytest.raises(M.MarketError, match="whole Desk file"):
        M.gate_change_blockers({}, 6000, journal=[], old_gate_bp=5000)
    assert M.gate_change_blockers({}, 6000, journal=[], old_gate_bp=5000, desk_file={M.JOB_LANES_KEY: {}}) == []


def test_fixZ3_2_a_settled_ordinary_job_whose_mark_lies_between_the_gates_blocks_the_change():
    world = make_world()
    _settled_at(world, 5500)
    m = world.market
    assert m._params.quality_gate_bp == 5000
    assert _blockers(m, 6000) == ["job-p"]          # 5500 passes 5000, fails 6000: its credit changes
    assert m.gate_change_preflight(6000) == ["job-p"]
    assert _blockers(m, 5501) == ["job-p"]
    assert _blockers(m, 5500) == []                  # 5500 passes both gates
    assert _blockers(m, 4000) == []                  # lowering below: 5500 passes both
    assert m.gate_change_preflight(5000) == []       # no change, no band
    # the journal alone is enough (a copy of the journal file with an empty Desk copy)
    assert M.gate_change_blockers({}, 6000, journal=m.journal(), old_gate_bp=5000,
                                  desk_file={M.JOB_LANES_KEY: {}}) == ["job-p"]  # FIX-AB1 item 5: the Desk copy is given


def test_fixZ3_2_a_job_marked_below_the_gate_blocks_a_lowering():
    world = make_world()
    J._delivered(world, job_id="job-q")
    world.market.verdict("job-q", 4500, M.METHOD_JUDGES, H)  # a mark on the delivery, journaled; not yet accepted
    m = world.market
    assert _blockers(m, 4000) == ["job-q"]   # 4500 fails 5000, passes 4000: the open job would close by other rules
    assert _blockers(m, 6000) == []
    assert m.gate_change_preflight(4000) == ["job-q"]


def test_fixZ3_2_an_open_review_plan_in_the_desk_file_blocks_the_change():
    world = make_world()
    J._delivered(world)
    world.market.dispute(world.dispute_record("bob", "job-1"))
    world.market.verdict("job-1", 5500, M.METHOD_JUDGES, H)  # decided: the review plan is staged in the Desk state
    m = world.market
    assert m.status("job-1") == M.STATUS_ACCEPTED and "job-1" in m._review_due
    # the Desk stores alone (an empty journal copy) already name it: its staged plan carries the mark
    assert _blockers(m, 6000, journal=[]) == ["job-1"]
    assert m.gate_change_preflight(6000) == ["job-1"]


def test_fixZ3_2_kept_plan_gates_are_still_listed():
    """The v15r5t rule (test_judges_v15r5t test C) is kept unchanged under the three-store call."""
    plan = {"gate_bp": 5000, "shares_bp": [1, 2]}
    low = dict(plan, gate_bp=4000)
    lanes = {"a": {M.HOLD_PAY_PLAN_KEY: plan}, "b": {M.HOLD_PAY_PLAN_KEY: low},
             "c": {M.HOLD_LAPSED_PLAN_KEY: {"x" * 64: low}}, "d": {}}
    assert M.gate_change_blockers(lanes, 5000, journal=[], old_gate_bp=5000,
                                  desk_file={M.JOB_LANES_KEY: lanes}) == ["b", "c"]  # FIX-AB1 item 5: with the Desk copy
    assert M.gate_change_blockers(lanes, 6000, journal=[], old_gate_bp=5000, desk_file={M.JOB_LANES_KEY: lanes}) == [
        "a", "b", "c"]
    with pytest.raises(M.MarketError, match="one copy, one moment"):
        M.gate_change_blockers(lanes, 6000, journal=[], old_gate_bp=5000, desk_file={M.JOB_LANES_KEY: {}})
