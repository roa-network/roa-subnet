"""FIX-AB part 1, item 5 (RC4 audits review M1, review M, review M2; RC3 review M1 carried; an owner ruling): the quality
gate pre-check (gate_change_blockers) refuses on ANY record that is not in its form and refuses to answer without the
whole Desk file copy.

On CANDIDATE-RELEASE-4 (an earlier candidate tree) roa/economy/market.py gate_change_blockers accepted desk_file=None and
then skipped every Desk-only blocker (open review / lock plans, pending copies, outbox items, finished-job markers);
_marks_between parsed a mapping naming the envelope schema only when it had a 'payload' (one without it was walked as a
plain mapping: no marks); a job lane of another kind was skipped; a journal item of any other mapping kind was walked;
and with no band (old gate = new gate) nothing was read at all. Each of those returned an answer (often []) that could
be taken as a clearance. Every test below except the keep guard FAILS on fixAA.
Set-up: tests/test_merge_fixZ3_gate_preflight.py (defs in-memory world). Written on a host without pytest: NOT run here.
"""

from __future__ import annotations

import pytest

import test_defs_j1_j7 as J
from _eco_util import H, make_world
from roa.economy import market as M
from roa.economy import signed as S

NO_DESK = "whole Desk file"
UNREADABLE = "cannot be read"
MALFORMED = "not in its form"


def _desk(m):
    return {M.JOB_LANES_KEY: m._job_lanes, M.REVIEW_DUE_KEY: m._review_due, M.LOCK_DUE_KEY: m._lock_due,
            M.PENDING_KEY: m._pending, M.OUTBOX_KEY: list(m._outbox.values()), M.TERMINAL_KEY: m._terminal}


def _open_review_plan():
    """job-1: disputed and decided at 5500: its staged review plan (a Desk-only blocker of a 5000 -> 6000 change)."""
    world = make_world()
    J._delivered(world)
    world.market.dispute(world.dispute_record("bob", "job-1"))
    world.market.verdict("job-1", 5500, M.METHOD_JUDGES, H)
    m = world.market
    assert "job-1" in m._review_due
    return m


def test_fixAB1_5_no_answer_without_the_whole_desk_file_copy():
    m = _open_review_plan()
    for desk in (None, {}, {M.REVIEW_DUE_KEY: m._review_due}):  # no Desk copy / one without its job lanes
        with pytest.raises(M.MarketError, match=NO_DESK):
            M.gate_change_blockers(m._job_lanes, 6000, journal=[], old_gate_bp=5000, desk_file=desk)
    # the Desk-only blocker is found once the Desk copy is given (fixAA answered [] without it)
    assert M.gate_change_blockers(m._job_lanes, 6000, journal=[], old_gate_bp=5000, desk_file=_desk(m)) == ["job-1"]


def test_fixAB1_5_a_signed_envelope_without_its_payload_is_refused_wherever_it_is():
    m = _open_review_plan()
    journal = m.journal()
    hollow = {name: value for name, value in journal[0].items() if name != "payload"}
    assert hollow["schema"] == S.ENVELOPE_SCHEMA
    with pytest.raises(M.MarketError, match=UNREADABLE):
        M.gate_change_blockers(m._job_lanes, 6000, journal=[*journal, hollow], old_gate_bp=5000, desk_file=_desk(m))
    unit = {"schema": M.JOURNAL_UNIT_SCHEMA, "seq": 1, "prev": M.JOURNAL_GENESIS_HASH, "records": [hollow], "hash": "0" * 64}
    with pytest.raises(M.MarketError, match=UNREADABLE):
        M.gate_change_blockers(m._job_lanes, 6000, journal=[unit], old_gate_bp=5000, desk_file=_desk(m))
    desk = _desk(m)
    desk[M.PENDING_KEY] = {"job-9": hollow}  # a pending copy that lost its payload
    with pytest.raises(M.MarketError, match=UNREADABLE):
        M.gate_change_blockers(m._job_lanes, 6000, journal=journal, old_gate_bp=5000, desk_file=desk)


def test_fixAB1_5_a_journal_item_or_lane_of_another_kind_is_refused():
    m = _open_review_plan()
    journal = m.journal()
    for odd in ({"job_id": "job-x", "quality_bp": 5500}, {"schema": "something/1", "records": []},
                {"schema": M.JOURNAL_UNIT_SCHEMA, "records": [{"job_id": "job-x", "quality_bp": 5500}]}):
        with pytest.raises(M.MarketError, match=MALFORMED):
            M.gate_change_blockers(m._job_lanes, 6000, journal=[*journal, odd], old_gate_bp=5000, desk_file=_desk(m))
    lanes = dict(m._job_lanes, **{"job-z": "not a lane"})
    desk = dict(_desk(m), **{M.JOB_LANES_KEY: lanes})
    with pytest.raises(M.MarketError, match=MALFORMED):
        M.gate_change_blockers(lanes, 6000, journal=journal, old_gate_bp=5000, desk_file=desk)
    desk = dict(_desk(m), **{M.REVIEW_DUE_KEY: "not a store"})
    with pytest.raises(M.MarketError, match=MALFORMED):
        M.gate_change_blockers(m._job_lanes, 6000, journal=journal, old_gate_bp=5000, desk_file=desk)


def test_fixAB1_5_no_band_still_reads_every_record_before_answering():
    m = _open_review_plan()
    journal = m.journal()
    hollow = {name: value for name, value in journal[0].items() if name != "payload"}
    with pytest.raises(M.MarketError, match=UNREADABLE):  # fixAA: [] (with no band nothing was read)
        M.gate_change_blockers(m._job_lanes, 5000, journal=[*journal, hollow], old_gate_bp=5000, desk_file=_desk(m))


def test_fixAB1_5_keep_guard_the_marketplace_preflight_answers_as_before():
    m = _open_review_plan()
    assert m.gate_change_preflight(6000) == ["job-1"]
    assert m.gate_change_preflight(5000) == []
    assert M.gate_change_blockers(m._job_lanes, 6000, journal=m.journal(), old_gate_bp=5000, desk_file=_desk(m)) == [
        "job-1"]
