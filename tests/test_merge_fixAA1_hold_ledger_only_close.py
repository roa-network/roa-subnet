"""FIX-AA part 1, finding AA1-3 (RC3 audit review M1; an owner ruling 'only the signed decision ends the hold',
an owner ruling; the rule FIX-Z2-2 gave PART decisions): a ledger-only close (no closing record anywhere) of a HELD-JUDGES
job a person decided (HOLD_PAY / HOLD_REFUND) is taken ONLY as the crash seam the live settle() can leave: the plan
settle() staged for THAT signed decision is in the Desk file, bound to it (with its proof), named by the close, and a
payment is exactly the pay plan kept with the decision. Anything else STOPS the start (no file changes).

On CANDIDATE-RELEASE-3 (an earlier candidate tree roa/economy/market.py _replay_reconcile, the `wanted = {HOLD_PAY: ...}`
check, then _ledger_only_plan) only the entry KIND and time were checked: a close with no plan, a close naming the plan but
paying other units, and a close whose kept plan is gone from the Desk file were adopted with a note. Those tests FAIL on
fixZ. The two real cuts (plan staged, ledger committed, cut before the marker / outbox save) are finished once from the
kept plan (keep guards: they pass on both trees).

Set-up copied from tests/test_judges_v15r5e.py (M3: job k held for a person, the ledger closes it alone) and
tests/test_merge_fixZ2_part_ledger_only_signed.py (staged-then-cut and real-cut seams). Written on a host without pytest:
NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import json

import pytest

import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round (as test_judges_v15r5e)
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M): the judges' Host (s1c) with category code/1 open
end_every_process = s1c.end_every_process
configured = r5.configured

UNPLANNED = "without the settlement plan the Desk file keeps for that signed decision"
NOT_SIGNED = "is not the movement the signed decision pays"
BOOT = "2026-11-24T01:00:00Z"  # inside the decision's 72 hours, after the notice wait (test_judges_v15r5e M3)


def _decided(tmp_path, monkeypatch, outcome):
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    m = w.market
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], outcome))
    w.clock.now = r5.SETTLE_AFTER
    return host, w


def _tax_bp(w, job):
    return 0 if job.record["demand_class"] == M.CLASS_SEED else w.market._params.job_tax_bp


@pytest.mark.parametrize("outcome, closure", [(M.HOLD_PAY, "settle"), (M.HOLD_REFUND, "refund")])
def test_fixAA1_3_a_ledger_only_close_of_a_decided_held_job_with_no_plan_stops_the_start(
        tmp_path, monkeypatch, configured, outcome, closure):
    host, w = _decided(tmp_path, monkeypatch, outcome)
    job = w.market._jobs["k"]
    if closure == "settle":
        w.ledger.settle("k", job.supplier, tax_bp=_tax_bp(w, job), gross_units=job.award_units, note="ledger only")
    else:
        w.ledger.refund("k", note="ledger only")
    w.ledger.save(host.ledger)  # the ledger FILE took the closure; the Desk file and the journal took nothing
    text = host.refused(UNPLANNED, now=BOOT)  # fixZ: adopted with a note
    assert "a person must review" in text


def test_fixAA1_3_a_close_naming_the_plan_but_paying_other_units_stops_the_start(tmp_path, monkeypatch, configured):
    host, w = _decided(tmp_path, monkeypatch, M.HOLD_PAY)
    m = w.market
    job = m._jobs["k"]
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "settle", s1c._die)  # settle() stages its plan, then dies AT the ledger call
        with pytest.raises(s1c.PowerCut):
            m.settle("k")
    entry = json.loads(host.desk.read_text())[M.REVIEW_DUE_KEY]["k"]
    assert entry["phase"] == "staged" and entry[M.PERSON_DECISION_KEY]["record_sha256"] == job.hold_decision_sha256
    plan = job.hold_pay_plan
    assert plan["split"] is False and len(plan["payouts"]) == 1
    supplier, units = plan["payouts"][0]
    w.ledger.settle("k", supplier, tax_bp=_tax_bp(w, job), gross_units=units - 1,
                    note=f"job k plan={entry['plan_sha256']}")  # names the plan, pays one unit less than signed
    w.ledger.save(host.ledger)
    text = host.refused(NOT_SIGNED, now=BOOT)  # fixZ: adopted (only the kind and the time were checked)
    assert f"'gross_units': {units - 1}" in text and f"'gross_units': {units}" in text


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixAA1_3_a_real_cut_whose_kept_plan_is_gone_from_the_desk_file_stops_the_start(
        tmp_path, monkeypatch, configured, outcome):
    host, w = _decided(tmp_path, monkeypatch, outcome)
    m = w.market
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_mark_terminal", s1c._die)  # a payment's first write after the commit
        patch.setattr(M.Marketplace, "_publish", s1c._die)  # a refund's first write after the commit
        with pytest.raises(s1c.PowerCut):
            m.settle("k")
    assert w.ledger.job_locked("k") is None  # the ledger committed the close
    raw = json.loads(host.desk.read_text())
    del raw[M.REVIEW_DUE_KEY]["k"]  # the plan the close names is not in the Desk file any more
    host.desk.write_text(json.dumps(raw, sort_keys=True))
    host.refused(UNPLANNED, now=BOOT)  # fixZ: _ledger_only_plan returned silently: adopted


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixAA1_3_keep_guard_a_real_cut_right_after_the_ledger_commit_is_finished_once_from_the_kept_plan(
        tmp_path, monkeypatch, configured, outcome):
    host, w = _decided(tmp_path, monkeypatch, outcome)
    m = w.market
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_mark_terminal", s1c._die)
        patch.setattr(M.Marketplace, "_publish", s1c._die)
        with pytest.raises(s1c.PowerCut):
            m.settle("k")
    head = w.ledger.head_hash()
    new = host.boot(BOOT)
    assert any("kept settlement plan matches" in note for note in new.market.replay_notes())
    new.market.tick()  # the recovery sweep writes the closing records from the kept plan
    assert new.ledger.head_hash() == head  # the ledger never moves again
    want = M.STATUS_SETTLED if outcome == M.HOLD_PAY else M.STATUS_REFUNDED
    assert new.market.status("k") == want
    closing = [item for item in new.market.journal()
               if S.parse(item).record().get("job_id") == "k"
               and S.parse(item).record()["schema"] in (M.SETTLEMENT_SCHEMA, M.REFUND_SCHEMA)]
    assert len(closing) == 1  # once
