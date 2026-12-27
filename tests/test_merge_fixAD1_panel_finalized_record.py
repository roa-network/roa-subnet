"""FIX-AD1 H2: the judging binding is fixed in a FINALIZED judging record when the judging completes, and the panel
answers are signed only on that record.

On CANDIDATE-RELEASE-6 the binding captured at judging input was a plain dict on the item and a writable field of the
ItemResult; signing hashed whatever the result held at signing time (result.to_dict()) and compared the result's current
binding with the market's. A result whose binding was set again after the judging (or a copy built with another binding)
was signed. Now the binding is read-only on the item and on the result, the judges' service finalizes a market-bound
result when the judging completes (record text + hash fixed once; the binding cannot be set again), and
check_panel_result refuses a result that is not finalized or that differs from its finalized record.

Set-up: the Rig of tests/test_merge_fixAA2_panel_verdict_e2e.py (real market files, the real judging service with stub
providers, the real answer store). Every test except the keep guard FAILS on RC6. Throwaway keys only. Written on a host
without pytest: the test server decides.
"""

from __future__ import annotations

import dataclasses

import pytest

import test_merge_fixAA2_panel_verdict_e2e as E2E
from roa.economy import market as M
from roa.economy import signed as S

FIXZ3_RULES = True  # the real gate (as the e2e module)


def _reopened(real):
    reopen = "cd" * 32

    def binding(self, job_id):
        info = dict(real(self, job_id))
        info["reopen_sha256"] = reopen
        info["panel_sha256"] = M.panel_binding_sha256(info["netuid"], job_id, info["delivery_sha256"],
                                                      info["drand_round"], info["phase"], reopen)
        return info

    return binding


def test_fixAD1_h2_the_service_finalizes_the_judging_record_and_the_binding_is_read_only(tmp_path):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    final = result.finalized_record()  # RC6: AttributeError (no finalized record)
    assert final is not None and final["record_sha256"] == result.to_dict()["record_sha256"]
    assert final["market_binding"] == m.panel_binding_of("job-1")
    with pytest.raises(AttributeError):
        result.market_binding = dict(m.panel_binding_of("job-1"), phase="appeal")
    with pytest.raises(TypeError):
        result.market_binding["phase"] = "appeal"  # read-only mapping
    assert result.finalized_record() == final


def test_fixAD1_h2_the_item_binding_is_read_only(tmp_path):
    from roa.judges.service import JudgeItem
    import test_judges_v10 as v10

    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    item = JudgeItem.for_market_job(m, "job-1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)
    assert item.market_binding == m.panel_binding_of("job-1")
    with pytest.raises(TypeError):
        item.market_binding["phase"] = "appeal"  # RC6: a plain dict, changed in place


def test_fixAD1_h2_a_binding_set_again_after_the_judging_is_never_signed(tmp_path, monkeypatch):
    """The market's binding changes (a reopen) and the old result's binding is set to the NEW one behind the class's back.
    RC6 compared the current field with the market and signed the old marks as the new judging's answers."""
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    old = rig.judge()
    fake = _reopened(M.Marketplace.panel_binding_of)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "panel_binding_of", fake)
        object.__setattr__(old, "market_binding", dict(m.panel_binding_of("job-1")))  # bypasses the guard
        with pytest.raises(mv.PanelVerdictRefused, match="changed after its judging completed"):
            mv.sign_panel_answers(m, "job-1", old, rig.judges)
        with pytest.raises(mv.PanelVerdictRefused, match="changed after its judging completed"):
            mv.give_panel_verdict(m, "job-1", old, rig.judges, rig.store)
    assert E2E._answers_on_disk(rig) == [] and m.status("job-1") == M.STATUS_REVIEW


def test_fixAD1_h2_a_copy_that_is_not_the_finalized_record_is_never_signed(tmp_path):
    """A copy of the result (same fields, the current binding) is no finalized judging record: RC6 signed it."""
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    copy = dataclasses.replace(rig.judge())
    assert copy.finalized_record() is None
    with pytest.raises(mv.PanelVerdictRefused, match="not a finalized judging record"):
        mv.give_panel_verdict(m, "job-1", copy, rig.judges, rig.store)
    assert E2E._answers_on_disk(rig) == []


def test_fixAD1_h2_keep_guard_the_answers_name_the_finalized_record(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    final = result.finalized_record()
    envelopes, _rows, judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    assert judging == final["record_sha256"]
    assert {S.parse(e).record()["judging_record_sha256"] for e in envelopes} == {final["record_sha256"]}
    signed = mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert signed["payload_sha256"] == m.journal()[-1]["payload_sha256"]
