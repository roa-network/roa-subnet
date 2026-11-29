"""FIX-AC1 H2 (RC4 audit finding H2, confirmed in the RC5 source by two seats; an owner ruling: the panel = the five
tier-S judges who gave THIS verdict).

RC5's producer compared a panel result only with the item and the round (plus the five-seat rules) and stamped the
market's CURRENT binding (delivery, phase, reopen record) onto whatever result it was given: a genuine result judged
before a reopen (or before an appeal) could be signed as the answers of the new judging. Now the market's binding is
taken at judging input (JudgeItem.for_market_job -> JudgeItem.market_binding), carried into the ItemResult and its
record hash, and compared with the market's binding BEFORE anything is signed or published; a result without one is
refused too.

Set-up: the Rig of tests/test_merge_fixAA2_panel_verdict_e2e.py (real market files, the real judging service with stub
providers, the real answer store). The binding change after the judging is made the way a reopen changes it (another
reopen record, so another binding hash), on the market's own binding reader. Every test except the keep guard FAILS on
RC5 (no market_binding on the item / result; the old result is signed and published under the new binding).
"""

from __future__ import annotations

import dataclasses

import pytest

import test_merge_fixAA2_panel_verdict_e2e as E2E
from roa.economy import market as M

FIXZ3_RULES = True  # the real gate (as the e2e module)


def test_fixAC1_h2_the_judging_record_carries_the_market_binding_it_was_judged_under(tmp_path):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    binding = m.panel_binding_of("job-1")
    assert result.market_binding == binding  # RC5: AttributeError (no binding carried)
    record = result.to_dict()
    assert record["market_binding"] == binding  # inside the record hash
    again = dataclasses.replace(result, market_binding=dict(binding, reopen_sha256="ab" * 32))
    assert again.to_dict()["record_sha256"] != record["record_sha256"]


def test_fixAC1_h2_a_result_judged_before_a_reopen_is_never_signed_under_the_new_binding(tmp_path, monkeypatch):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    old = rig.judge()  # judged under the binding before the reopen
    real = M.Marketplace.panel_binding_of
    reopen = "cd" * 32

    def reopened(self, job_id):
        info = dict(real(self, job_id))
        info["reopen_sha256"] = reopen
        info["panel_sha256"] = M.panel_binding_sha256(info["netuid"], job_id, info["delivery_sha256"],
                                                      info["drand_round"], info["phase"], reopen)
        return info

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "panel_binding_of", reopened)
        with pytest.raises(mv.PanelVerdictRefused, match="another market binding"):
            mv.sign_panel_answers(m, "job-1", old, rig.judges)
        with pytest.raises(mv.PanelVerdictRefused, match="another market binding"):
            mv.give_panel_verdict(m, "job-1", old, rig.judges, rig.store)
    assert E2E._answers_on_disk(rig) == [] and m.status("job-1") == M.STATUS_REVIEW  # nothing signed or published


def test_fixAC1_h2_a_result_judged_before_an_appeal_is_never_signed_as_the_appeal(tmp_path, monkeypatch):
    """The phase alone changing (dispute -> appeal) with the market's flags following it: the RC5 phase check compared the
    market with itself and let the dispute result through as the appeal's."""
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    old = rig.judge()
    real_binding, real_fields = M.Marketplace.panel_binding_of, M.Marketplace.judge_fields

    def appealed(self, job_id):
        info = dict(real_binding(self, job_id), phase="appeal")
        info["panel_sha256"] = M.panel_binding_sha256(info["netuid"], job_id, info["delivery_sha256"],
                                                      info["drand_round"], "appeal", info["reopen_sha256"])
        return info

    def fields(self, job_id):
        return dict(real_fields(self, job_id), appeal=True)

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "panel_binding_of", appealed)
        patch.setattr(M.Marketplace, "judge_fields", fields)
        with pytest.raises(mv.PanelVerdictRefused, match="another market binding"):
            mv.give_panel_verdict(m, "job-1", old, rig.judges, rig.store)
    assert E2E._answers_on_disk(rig) == []


def test_fixAC1_h2_a_result_with_no_market_binding_is_refused_before_signing(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    bare = dataclasses.replace(rig.judge(), market_binding=None)  # RC5: TypeError (no such field)
    with pytest.raises(mv.PanelVerdictRefused, match="no market binding"):
        mv.give_panel_verdict(m, "job-1", bare, rig.judges, rig.store)
    assert E2E._answers_on_disk(rig) == []


def test_fixAC1_h2_keep_guard_a_result_judged_under_the_current_binding_gives_the_verdict(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    signed = mv.give_panel_verdict(m, "job-1", rig.judge(), rig.judges, rig.store)
    assert signed["payload_sha256"] == m.journal()[-1]["payload_sha256"]
    assert len(E2E._answers_on_disk(rig)) == 5
