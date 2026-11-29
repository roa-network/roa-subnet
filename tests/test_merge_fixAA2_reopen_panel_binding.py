"""FIX-AA part 2, item 4 (RC3 audit review M-1; an owner ruling 'a reopened review is judged afresh',
an owner ruling 'the five senior judges who GAVE the verdict'): a held Rail E part dispute gets a late judges'
verdict (evidence only, with its five signed panel answers), then the person REOPENS it (PART_REOPEN). On
CANDIDATE-RELEASE-3 (an earlier candidate tree roa/economy/market.py _panel_binding: netuid, job, delivery, derived round,
phase only) the reopened review had the SAME panel binding: verdict() after the reopen took the stale pre-reopen answers
as a fresh judging, and the answer store's keys (judge, job, binding) collided across the two judgings. Now the binding of
a reopened part dispute also names the reopen record (reopen_sha256): stale answers are refused; a fresh judging's
answers are taken and every start agrees. A job never reopened keeps the FIX-Z3-1 binding byte for byte.

The first two tests FAIL on fixZ (stale answers taken; no panel_binding_of). Runs with the real gate (FIXZ3_RULES).
Set-up copied from tests/test_merge_fixZ3_panel_evidence.py + tests/_fixY2_util.py. Written on a host without pytest:
NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import re

import pytest

import _fixY2_util as U
import test_merge_fixI_part_decisions as I
import test_merge_fixZ3_panel_evidence as Z3
from _eco_util import APPEAL_ANSWERS, H
from roa.common.canonical import hash_canonical
from roa.economy import definitions as DEF
from roa.economy import market as M

FIXZ3_RULES = True  # the real gate (tests/conftest.py _roa_market_before_fixZ3)
MARKS = Z3.MARKS


def _rows_for(m, job_id, marks=MARKS):
    """Five rows + published answers for THE judging the market names now (panel_binding_of: the one binding verdict()
    checks)."""
    info = m.panel_binding_of(job_id)
    rows = []
    for i, mark in enumerate(marks):
        row = {"judge": f"judge-{i}", "tier": "S", "local": False, "job_id": job_id,
               "delivery_sha256": info["delivery_sha256"], "drand_round": info["drand_round"], "phase": info["phase"],
               "quality_bp": mark}
        answer = {name: row[name] for name in M.PANEL_JUDGE_ANSWER_FIELDS}
        answer["panel_sha256"] = info["panel_sha256"]
        row["proof_sha256"] = DEF.appeal_answer_sha256(answer)
        APPEAL_ANSWERS[(row["judge"], job_id, info["panel_sha256"])] = answer
        rows.append(row)
    return rows, info["panel_sha256"]


def _late_then_reopened(tmp_path):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    stale = Z3._rows(m)  # the late verdict's five answers, under the pre-reopen binding
    old_binding = Z3._binding(m, "job-1")[0]
    late = m.verdict("job-1", 9000, M.METHOD_JUDGES, H, panel_answers=stale)
    assert Z3._record(late)["schema"] == M.PART_LATE_VERDICT_SCHEMA
    reopen = m.apply_part_decision(I._part(m, M.PART_REOPEN, world.clock.now))
    assert m.status("job-1") == M.STATUS_REVIEW
    return world, files, stale, old_binding, reopen


def test_fixAA2_4_stale_pre_reopen_panel_answers_never_pass_a_verdict_after_the_reopen(tmp_path):
    world, files, stale, old_binding, reopen = _late_then_reopened(tmp_path)
    m = world.market
    before, units = files.read(), len(m.journal())
    with pytest.raises(M.MarketError, match=re.escape(Z3.BAD[:50])):  # fixZ: taken (the same binding)
        m.verdict("job-1", 9000, M.METHOD_JUDGES, H, panel_answers=[dict(row) for row in stale])
    assert files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


def test_fixAA2_4_the_reopened_judging_has_its_own_binding_and_its_answers_are_taken_live_and_at_every_start(tmp_path):
    world, files, stale, old_binding, reopen = _late_then_reopened(tmp_path)
    m = world.market
    info = m.panel_binding_of("job-1")  # fixZ: no such call (and the binding did not change)
    assert info["reopen_sha256"] == reopen["payload_sha256"] and info["phase"] == M.PANEL_PHASE_DISPUTE
    assert info["panel_sha256"] != old_binding
    rows, binding = _rows_for(m, "job-1")
    assert all((row["judge"], "job-1", old_binding) in APPEAL_ANSWERS for row in stale)  # no key collision
    signed = m.verdict("job-1", 9000, M.METHOD_JUDGES, H, panel_answers=rows)
    record = Z3._record(signed)
    assert record["schema"] == M.VERDICT_SCHEMA and record["panel_sha256"] == binding
    world = U.restart(world, files)  # replay: the late verdict under the old binding, the fresh one under the new
    U.restart(world, files)


def test_fixAA2_4_keep_guard_a_job_never_reopened_keeps_the_fixZ3_binding_byte_for_byte(tmp_path):
    world, files = Z3._disputed(tmp_path)
    m = world.market
    info = m.panel_binding_of("job-1")
    job = m._jobs["job-1"]
    assert info["reopen_sha256"] is None
    assert info["panel_sha256"] == hash_canonical({
        "netuid": m._netuid, "job_id": "job-1", "delivery_sha256": job.delivery_sha256,
        "drand_round": m.judge_round_for(job.record["deadline_utc"]), "phase": "dispute"})
    assert M.panel_binding_sha256(m._netuid, "job-1", job.delivery_sha256, info["drand_round"], "dispute") \
        == info["panel_sha256"]
