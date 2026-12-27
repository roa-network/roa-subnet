"""FIX-AC2 (RC5 + FIX-AC1 release round; finding from the test-server rerun a test-server log: x3 runs, 1 failed).

FIX-AC1 H2 takes the market's panel binding (subnet, job, delivery hash, drand round, phase, reopen record) when a
dispute / appeal judging item is built (JudgeItem.for_market_job -> Marketplace.panel_binding_of). After a restart
with no live job only the persisted Desk record is left. That record carries the dispute / appeal flags, but NOT the
binding facts (delivery hash, reopen record). So the build must fail closed, and the signing check must still refuse
on mismatch when a live job exists.

Decision (FIX-AC2, option b): fail closed by design. Persisting the binding facts would need a new durable write at the
part-reopen site, which cannot be verified without running the suite on the test server.

Checks:
  1. after a restart with no live job, a dispute / appeal item is NOT built, and nothing is written (fail closed);
  2. the persisted flags still survive the restart (unchanged RC5 expectation);
  3. a job with no dispute / appeal flag still builds after a restart (the rule is only for disputed / appealed jobs);
  4. with the live job, the item carries the market's binding, equal to panel_binding_of (keep guard);
  5. a result judged under an older binding is refused at signing: covered by the FIX-AC1 H2 test
     tests/test_merge_fixAC1_panel_result_binding.py (kept unchanged here, not repeated).

Set-up: the same market world as tests/test_judges_v11.py (real market files; test world only).
"""

from __future__ import annotations

import json

import pytest

import test_judges_v10 as v10
import test_judges_v11 as v11
from roa.judges.service import JudgeItem


def _disputed_world(tmp_path):
    w, M = v11._market_world(tmp_path)
    m = w.market
    m._job_lanes["job-1"] = {"lane": None, "posted_value_usd_micro": 30 * v11.MICRO, "posted_day": "2026-11-13",
                             "rubric_sha256": v10.H, "drand_round": 1000, "dispute": False, "appeal": False}
    m.dispute(w.dispute_record("bob", "job-1"))
    m.verdict("job-1", 3000, M.METHOD_JUDGES, "ab" * 32)
    m.mark_appeal("job-1")
    return w, M, m


def test_fixAC2_restart_build_for_a_disputed_job_is_refused_and_writes_nothing(tmp_path):
    w, M, m = _disputed_world(tmp_path)
    desk = tmp_path / "desk.json"
    lanes_before = json.dumps(m._job_lanes, sort_keys=True)
    bytes_before = desk.read_bytes()
    del m._jobs["job-1"]  # restart: only the persisted record is left
    assert m.judge_fields("job-1")["dispute"] is True and m.judge_fields("job-1")["appeal"] is True  # flags survive
    with pytest.raises(M.MarketError, match="unknown job"):
        JudgeItem.for_market_job(m, "job-1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)
    assert json.dumps(m._job_lanes, sort_keys=True) == lanes_before  # nothing changed in memory
    assert desk.read_bytes() == bytes_before  # nothing written to the Desk file


def test_fixAC2_restart_build_for_an_undisputed_job_still_works(tmp_path):
    w, M = v11._market_world(tmp_path)
    m = w.market
    m._job_lanes["job-1"] = {"lane": None, "posted_value_usd_micro": 30 * v11.MICRO, "posted_day": "2026-11-13",
                             "rubric_sha256": v10.H, "drand_round": 1000, "dispute": False, "appeal": False}
    del m._jobs["job-1"]  # restart, no dispute, no appeal: the rule is only for disputed / appealed judgings
    it = JudgeItem.for_market_job(m, "job-1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)
    assert it.dispute is False and it.appeal is False
    assert it.market_binding is None


def test_fixAC2_live_disputed_item_carries_the_market_binding(tmp_path):
    w, M = v11._market_world(tmp_path)
    m = w.market
    m._job_lanes["job-1"] = {"lane": None, "posted_value_usd_micro": 30 * v11.MICRO, "posted_day": "2026-11-13",
                             "rubric_sha256": v10.H, "drand_round": 1000, "dispute": False, "appeal": False}
    # FIX-AC2b (test-server run a test-server log): the world posts a default rubric hash on the live job ('ab' * 32). The test passes
    # v10.RUBRIC, whose sha256 is v10.H, so the live job's posted rubric is set to v10.H (test set-up only; the check at
    # service.py still compares the text with the posted hash and is unchanged)
    m._jobs["job-1"].record["rubric_sha256"] = v10.H
    # FIX-AC2c (test-server run a test-server log): a live job's judge_fields gives drand_round = job.judge_round, which is None until
    # the judging round is fixed (market.judge_fields, the live branch). The real path fixes it with fix_judge_round() and no
    # argument: the round is derived from the job's deadline (judge_round_for), so the test does not choose a number.
    m.fix_judge_round("job-1")
    m.dispute(w.dispute_record("bob", "job-1"))
    it = JudgeItem.for_market_job(m, "job-1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)
    assert it.dispute is True
    assert it.market_binding is not None
    assert it.market_binding["panel_sha256"] == m.panel_binding_of("job-1")["panel_sha256"]
