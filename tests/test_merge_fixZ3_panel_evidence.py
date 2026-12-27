"""FIX-Z part 3, finding Z3-1 (RC2 audit review M + review M5, RC1 carry; an owner ruling 'disputes and appeals keep the
FULL panel of 5 tier-S judges', an owner ruling/Q-2 'every dispute and appeal verdict gets the 5-judge check, at every start
too', an owner ruling): a dispute verdict and a late verdict on a held part dispute must name the FIVE senior judges who
actually GAVE it (panel_answers: five distinct authorised tier-S, non-local judges, each bound to this job, delivery,
drand round and phase, each proof the hash of the judge's own signed answer read back through appeal_answer_of, the
verdict's mark their median), not only the panel the market asked for; live AND at every start.

FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): there verdict() has no panel_answers (TypeError), a dispute verdict
with no evidence is taken, a late part verdict is recorded with no panel check, and a start replays a dispute verdict
record that names no judges. This module runs with the real gate (FIXZ3_RULES = True; tests/conftest.py puts the gate
aside only for the older test files, as for the v15r3 / v15r5e / v15r5f gates).

Set-up copied from tests/_fixY2_util.py + tests/test_merge_fixZ1_qb_intake.py (defs durable world: all three files, real
restarts) and tests/test_defs_j1_j7._ap (published judge answers in _eco_util.APPEAL_ANSWERS). Throwaway keys only.
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import re

import pytest

import _fixY2_util as U
import test_defs_j1_j7 as J
from _eco_util import APPEAL_ANSWERS, H
from roa.common.canonical import hash_canonical
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.economy import signed as S

FIXZ3_RULES = True  # the real gate (tests/conftest.py _roa_market_before_fixZ3)

MISSING = getattr(M, "PANEL_EVIDENCE_MISSING", "names the five senior judges who gave it")
BAD = getattr(M, "PANEL_EVIDENCE_BAD", "the five senior judges named for this verdict do not hold")
MARKS = (9000, 8000, 9500, 9000, 7000)  # median 9000


def _record(signed):
    """FIX-Z5: the record inside the signed envelope verdict() returns (S.Signed.to_dict: 'payload' is the record's
    canonical JSON TEXT, never a mapping), read as every other market test reads it (S.parse(...).record())."""
    return S.parse(signed).record()


def _binding(m, job_id, phase=None):
    """The test's own copy of the binding (market.panel_binding_sha256): subnet, job, delivery, DERIVED round, phase."""
    job = m._jobs[job_id]
    rnd = m.judge_round_for(job.record["deadline_utc"])
    phase = phase or ("appeal" if job.appealed else "dispute")
    return hash_canonical({"netuid": m._netuid, "job_id": job_id, "delivery_sha256": job.delivery_sha256,
                           "drand_round": rnd, "phase": phase}), rnd, phase


def _rows(m, job_id="job-1", marks=MARKS, publish=True, **over):
    """Five panel rows for this job's judging, each answer published (as test_defs_j1_j7._ap publishes appeal answers)
    so that its proof is the hash of the judge's own answer; over changes fields of EVERY row before the proofs."""
    binding, rnd, phase = _binding(m, job_id)
    job = m._jobs[job_id]
    rows = []
    for i, mark in enumerate(marks):
        row = {"judge": f"judge-{i}", "tier": "S", "local": False, "job_id": job_id,
               "delivery_sha256": job.delivery_sha256, "drand_round": rnd, "phase": phase, "quality_bp": mark}
        row.update(over)
        rows.append(row)
    for row in rows:
        answer = {name: row[name] for name in ("judge", "job_id", "delivery_sha256", "drand_round", "phase", "quality_bp")}
        answer["panel_sha256"] = binding
        row["proof_sha256"] = DEF.appeal_answer_sha256(answer)
        if publish:
            APPEAL_ANSWERS[(row["judge"], row["job_id"], binding)] = answer
    return rows


def _disputed(tmp_path):
    world, files = U.durable_world(tmp_path)
    J._delivered(world)  # job-1: judges-checked, delivered
    world.market.dispute(world.dispute_record("bob", "job-1"))
    assert world.market.status("job-1") == M.STATUS_REVIEW
    return world, files


def _unchanged(world, files, before, units, status=M.STATUS_REVIEW):
    assert files.read() == before and len(world.market.journal()) == units
    assert world.market.status("job-1") == status


# ---------------------------------------------------------------- bad evidence cases (each with the right panel plan)

def _four(m):
    return _rows(m, marks=MARKS[:4])


def _six(m):
    return _rows(m, marks=MARKS + (9000,))


def _unauthorised(m):
    rows = _rows(m)
    rows[0]["judge"] = "judge-not-listed"
    return rows


def _tier_a(m):
    return _rows(m, tier="A")


def _local(m):
    return _rows(m, local=True)


def _twice(m):
    rows = _rows(m)
    rows[1] = dict(rows[0])
    return rows


def _other_job(m):
    rows = _rows(m)
    for row in rows:
        row["job_id"] = "job-2"  # answers given for another job
    return rows


def _other_delivery(m):
    return _rows(m, delivery_sha256="ef" * 32)


def _other_round(m):
    job = m._jobs["job-1"]
    return _rows(m, drand_round=m.judge_round_for(job.record["deadline_utc"]) + 1)


def _other_phase(m):
    return _rows(m, phase="appeal")


def _unpublished(m):
    rows = _rows(m)
    binding = _binding(m, "job-1")[0]
    for row in rows:  # the answers of an earlier test share the same key (one test store): taken away here
        APPEAL_ANSWERS.pop((row["judge"], "job-1", binding), None)
    return rows


def _answer_says_other(m):
    rows = _rows(m)
    binding = _binding(m, "job-1")[0]
    answer = dict(APPEAL_ANSWERS[(rows[2]["judge"], "job-1", binding)], quality_bp=1000)
    APPEAL_ANSWERS[(rows[2]["judge"], "job-1", binding)] = answer
    rows[2]["proof_sha256"] = DEF.appeal_answer_sha256(answer)  # the proof IS the answer's hash; the answer differs
    return rows


def _answer_other_binding(m):
    rows = _rows(m)
    binding = _binding(m, "job-1")[0]
    answer = dict(APPEAL_ANSWERS[(rows[0]["judge"], "job-1", binding)], panel_sha256=_binding(m, "job-1", "appeal")[0])
    APPEAL_ANSWERS[(rows[0]["judge"], "job-1", binding)] = answer
    rows[0]["proof_sha256"] = DEF.appeal_answer_sha256(answer)
    return rows


BAD_CASES = [_four, _six, _unauthorised, _tier_a, _local, _twice, _other_job, _other_delivery, _other_round,
             _other_phase, _unpublished, _answer_says_other, _answer_other_binding]


def test_fixZ3_1_a_dispute_verdict_naming_no_judges_is_refused_and_changes_nothing(tmp_path):
    world, files = _disputed(tmp_path)
    m = world.market
    assert m._five_senior_problem(m._jobs["job-1"].posted_value_usd_micro, m._jobs["job-1"].lane, True, False) is None
    before, units = files.read(), len(m.journal())
    with pytest.raises(M.MarketError, match=re.escape(MISSING[:60])):
        m.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # the panel PLAN is right; who gave it is not named
    _unchanged(world, files, before, units)


@pytest.mark.parametrize("bad", BAD_CASES, ids=[case.__name__.strip("_") for case in BAD_CASES])
def test_fixZ3_1_dispute_verdict_evidence_that_does_not_hold_is_refused_then_the_right_five_are_taken(tmp_path, bad):
    world, files = _disputed(tmp_path)
    m = world.market
    before, units = files.read(), len(m.journal())
    with pytest.raises(M.MarketError, match=re.escape(BAD[:50])):
        m.verdict("job-1", 9000, M.METHOD_JUDGES, H, panel_answers=bad(m))
    _unchanged(world, files, before, units)
    rows = _rows(m)
    with pytest.raises(M.MarketError, match="median"):
        m.verdict("job-1", 8000, M.METHOD_JUDGES, H, panel_answers=rows)  # the mark is not the five judges' median
    _unchanged(world, files, before, units)
    signed = m.verdict("job-1", 9000, M.METHOD_JUDGES, H, panel_answers=list(reversed(rows)))
    record = _record(signed)
    assert record["panel_sha256"] == _binding(m, "job-1")[0]
    assert record["panel_answers"] == sorted(rows, key=lambda row: row["judge"])  # signed in, in the Desk's order
    assert m.status("job-1") == M.STATUS_ACCEPTED and m.journal()[-1]["payload_sha256"] == signed["payload_sha256"]
    world = U.restart(world, files)  # every start checks them again and takes them
    U.restart(world, files)


def test_fixZ3_1_a_start_stops_on_a_dispute_verdict_record_that_names_no_judges(tmp_path, monkeypatch):
    world, files = _disputed(tmp_path)
    m = world.market
    with monkeypatch.context() as patch:
        # the record an older build writes (no panel keys), signed by this Desk: what a start must refuse
        patch.setattr(M.Marketplace, "_panel_evidence", lambda self, *a, **k: {}, raising=False)
        m.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    m._save_desk_counts()  # the next save drops the verdict's pending copy (the journal holds it)
    for _ in range(2):
        U.refused(world, files, re.escape(MISSING[:60]))


@pytest.mark.parametrize("forge", ["duplicate judge", "other delivery", "not the median", "keys apart"])
def test_fixZ3_1_a_start_stops_on_signed_panel_evidence_that_does_not_hold(tmp_path, monkeypatch, forge):
    world, files = _disputed(tmp_path)
    m = world.market
    rows = sorted(_rows(m), key=lambda row: row["judge"])
    binding = _binding(m, "job-1")[0]
    if forge == "duplicate judge":
        rows[1] = dict(rows[0])
        evidence = {"panel_sha256": binding, "panel_answers": rows}
    elif forge == "other delivery":
        job = m._jobs["job-1"]
        other = hash_canonical({"netuid": m._netuid, "job_id": "job-1", "delivery_sha256": "ef" * 32,
                                "drand_round": m.judge_round_for(job.record["deadline_utc"]), "phase": "dispute"})
        evidence = {"panel_sha256": other, "panel_answers": rows}
    elif forge == "not the median":
        for row in rows:
            row["quality_bp"] = 3000
        evidence = {"panel_sha256": binding, "panel_answers": rows}
    else:
        evidence = {"panel_answers": rows}
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_panel_evidence", lambda self, *a, **k: dict(evidence), raising=False)
        m.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    m._save_desk_counts()
    for _ in range(2):
        U.refused(world, files, "five senior judges|panel")


def test_fixZ3_1_a_late_verdict_on_a_held_part_dispute_names_its_five_senior_judges_live_and_at_replay(tmp_path):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    before, units = files.read(), len(m.journal())
    with pytest.raises(M.MarketError, match=re.escape(MISSING[:60])):
        m.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # labelled a judges' verdict only with its judges
    with pytest.raises(M.MarketError, match=re.escape(BAD[:50])):
        m.verdict("job-1", 9000, M.METHOD_JUDGES, H, panel_answers=_tier_a(m))
    assert files.read() == before and len(m.journal()) == units and m._jobs["job-1"].part_late_verdicts == []
    rows = _rows(m)
    signed = m.verdict("job-1", 9000, M.METHOD_JUDGES, H, panel_answers=rows)
    record = _record(signed)
    assert record["schema"] == M.PART_LATE_VERDICT_SCHEMA and record["panel_sha256"] == _binding(m, "job-1")[0]
    assert record["panel_answers"] == sorted(rows, key=lambda row: row["judge"])
    assert "job-1" in J._held_for_a_person(m) and m._jobs["job-1"].part_late_verdicts == [signed["payload_sha256"]]
    world = U.restart(world, files)
    U.restart(world, files)


def test_fixZ3_1_a_start_stops_on_a_late_part_verdict_record_that_names_no_judges(tmp_path, monkeypatch):
    world, files, _deadline = U.held(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_panel_evidence", lambda self, *a, **k: {}, raising=False)
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    world.market._save_desk_counts()
    for _ in range(2):
        U.refused(world, files, re.escape(MISSING[:60]))


def test_fixZ3_1_the_review_mark_of_a_seeded_refusal_names_its_five_senior_judges(tmp_path):
    world, files = U.durable_world(tmp_path)
    J._seed_delivered(world)
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)  # the mark on the delivery: not a dispute, no panel rows
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))
    assert world.market.status("seed-1") == M.STATUS_REVIEW
    m = world.market
    before, units = files.read(), len(m.journal())
    with pytest.raises(M.MarketError, match=re.escape(MISSING[:60])):
        m.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    assert files.read() == before and len(m.journal()) == units and m._jobs["seed-1"].review_mark_bp is None
    signed = m.verdict("seed-1", 9000, M.METHOD_JUDGES, H, panel_answers=_rows(m, "seed-1"))
    assert _record(signed)["appeal_pending"] is True and len(_record(signed)["panel_answers"]) == 5
    assert m._jobs["seed-1"].review_mark_bp == 9000
    world = U.restart(world, files)
    U.restart(world, files)


def test_fixZ3_1_panel_answers_belong_only_to_a_dispute_verdict(tmp_path):
    world, files = U.durable_world(tmp_path)
    J._delivered(world)
    m = world.market
    before, units = files.read(), len(m.journal())
    with pytest.raises(M.MarketError, match="panel_answers belong to a dispute verdict"):
        m.verdict("job-1", 9000, M.METHOD_JUDGES, H, panel_answers=_rows(m))  # a mark on a delivery
    assert files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_DELIVERED
