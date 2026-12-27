"""FIX-AE1 H2: only the judging service finalizes a judging record (a private capability), the job facts and the judging binding
are read as one snapshot (read twice, equal, and naming this job's round and phase), and the answers are signed on the
finalized record.

On CANDIDATE-RELEASE-7 finalize_judging() took no capability (any copy could be finalized), the item read the facts and the
binding in two separate readings, and signing and the verdict used the live result's mark. Every test except the keep guard
FAILS on RC7. Set-up: the Rig of tests/test_merge_fixAA2_panel_verdict_e2e.py. Throwaway keys only. Written on a host without
pytest: the test server decides.
"""

from __future__ import annotations

import dataclasses

import pytest

import test_judges_v10 as v10
import test_merge_fixAA2_panel_verdict_e2e as E2E
from roa.judges.service import JudgeItem

FIXZ3_RULES = True  # the real gate (as the e2e module)


def test_fixAE1_h2_a_copy_cannot_be_finalized_without_the_service_capability(tmp_path):
    rig = E2E.Rig(tmp_path)
    rig.disputed()
    result = rig.judge()
    assert result.finalized_record() is not None  # the judging service finalized the record
    copy = dataclasses.replace(result)
    with pytest.raises(PermissionError):
        copy.finalize_judging()
    with pytest.raises(PermissionError):
        copy.finalize_judging(object())
    assert copy.finalized_record() is None


def test_fixAE1_h2_a_copy_with_another_binding_is_refused_at_signing(tmp_path):
    """RC7 let a caller finalize a copy whose binding was replaced, and signed it."""
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    copy = dataclasses.replace(result, market_binding=dict(m.panel_binding_of("job-1")))
    with pytest.raises(PermissionError):
        copy.finalize_judging()
    with pytest.raises(mv.PanelVerdictRefused, match="not a finalized judging record"):
        mv.give_panel_verdict(m, "job-1", copy, rig.judges, rig.store)
    assert E2E._answers_on_disk(rig) == []


def test_fixAE1_h2_a_job_read_that_changes_between_its_two_readings_is_refused(tmp_path, monkeypatch):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    real = m.judge_fields
    calls = {"n": 0}

    def changing(job_id):
        calls["n"] += 1
        fields = dict(real(job_id))
        if calls["n"] >= 2:  # the second reading differs (a value changed between the two readings)
            fields["value_usd_micro"] = int(fields["value_usd_micro"]) + 1
        return fields

    monkeypatch.setattr(m, "judge_fields", changing)
    with pytest.raises(ValueError, match="changed while it was read"):
        JudgeItem.for_market_job(m, "job-1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)


def test_fixAE1_h2_a_binding_naming_another_round_is_refused_by_the_item(tmp_path, monkeypatch):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    real = m.panel_binding_of
    monkeypatch.setattr(m, "panel_binding_of",
                        lambda job_id: dict(real(job_id), drand_round=int(real(job_id)["drand_round"]) + 1))
    with pytest.raises(ValueError, match="does not name this job's round or phase"):
        JudgeItem.for_market_job(m, "job-1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)


def test_fixAE1_h2_keep_guard_a_service_judged_result_is_finalized_and_signed(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    final = result.finalized_record()
    assert final is not None and final["market_binding"] == m.panel_binding_of("job-1")
    signed = mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert signed["payload_sha256"] == m.journal()[-1]["payload_sha256"]
    assert len(E2E._answers_on_disk(rig)) == 5
