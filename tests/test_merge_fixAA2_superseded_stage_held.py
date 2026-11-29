"""FIX-AA part 2, item 3 (RC3 audit review H-2), HELD-JUDGES part (v15r5h replace-once; an owner ruling,
an owner ruling): job k held for a person; the first HOLD_PAY decision's settle() STAGES its plan (with its
person_decision binding + proof) and the ledger call fails; at exactly 72 h the decision has lapsed and the ONE
replacement is taken. On CANDIDATE-RELEASE-3 (an earlier candidate tree) apply_hold_decision left the staged plan: a
HOLD_REFUND replacement was refused by _stage_plan for ever ('no longer matches the job'), and a HOLD_REOPEN replacement
kept the stage + binding, which _note_outcome then copied onto the fresh verdict's entry. Every test FAILS on fixZ.
Set-up copied from tests/test_judges_v15r5h.py (_replaced_once, s1c Host, real files). Written on a host without pytest:
NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
from roa.economy import escrow as E
from roa.economy import market as M

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round (as test_judges_v15r5h)
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
# FIX-AA3: conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open (as v15r5h, whose
# module name opts in by itself). Without it every post_job is refused by DEFS J4 before the test reaches its subject.
ROA_JUDGES_OPEN_CATEGORIES = True
end_every_process = s1c.end_every_process
configured = r5.configured

USE_MARK = "2026-11-26T12:00:00Z"  # exactly 72 h after r5.DECIDED: the first held decision has lapsed


def _transient(*_args, **_kwargs):
    raise RuntimeError("transient fault at the ledger call (test): nothing moved")


def _entry(desk_path, job_id):
    return (json.loads(open(desk_path, encoding="utf-8").read()).get(M.REVIEW_DUE_KEY) or {}).get(job_id)


def _no_stale_stage(entry, old_sha):
    """The Desk entry holds nothing of the replaced decision's stage (gone, or a review entry without it)."""
    if entry is None:
        return True
    binding = entry.get(M.PERSON_DECISION_KEY)
    return (binding is None or binding.get("record_sha256") != old_sha) and not (
        binding is None and any(key in entry for key in ("phase", M.PERSON_DECISION_PROOF_KEY)))


def _hold_staged_then_lapsed(tmp_path, monkeypatch):
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    d1 = r5._decision("k", m._jobs["k"], M.HOLD_PAY)
    m.apply_hold_decision(d1)
    w.clock.now = r5.SETTLE_AFTER  # after the notice wait, D1 12 h old
    head = w.ledger.head_hash()
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "settle", _transient)
        with pytest.raises(Exception):
            m.settle("k")
    assert w.ledger.head_hash() == head and w.ledger.job_locked("k") is not None
    staged = _entry(host.desk, "k")
    assert staged["phase"] == "staged" and staged[M.PERSON_DECISION_KEY]["record_sha256"] == d1["payload_sha256"]
    w.clock.now = USE_MARK  # D1 has lapsed unused
    return host, w, d1


def test_fixAA2_3_a_hold_pay_replaced_by_a_refund_drops_the_stage_and_refunds_once(tmp_path, monkeypatch, configured):
    host, w, d1 = _hold_staged_then_lapsed(tmp_path, monkeypatch)
    m = w.market
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_REFUND, decided=USE_MARK,
                                       **{M.HOLD_REPLACES_KEY: d1["payload_sha256"]}))
    entry = _entry(host.desk, "k")
    assert _no_stale_stage(entry, d1["payload_sha256"]), entry  # fixZ: D1's stage + binding kept
    assert m.settle("k") is None  # fixZ: refused ('no longer matches the job')
    assert m.status("k") == M.STATUS_REFUNDED and w.ledger.job_locked("k") is None
    host.restart(w, "2026-11-26T12:30:00Z")


def test_fixAA2_3_a_hold_reopen_replacement_carries_no_stale_binding(tmp_path, monkeypatch, configured):
    host, w, d1 = _hold_staged_then_lapsed(tmp_path, monkeypatch)
    m = w.market
    stale = json.loads(json.dumps(m._review_due["k"]))
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_REOPEN, decided=USE_MARK,
                                       **{M.HOLD_REPLACES_KEY: d1["payload_sha256"]}))
    assert m.status("k") == M.STATUS_REVIEW
    entry = _entry(host.desk, "k")
    assert _no_stale_stage(entry, d1["payload_sha256"]), entry  # fixZ: kept (and copied onto the fresh verdict)
    # an RC3-written Desk entry (the stale stage still there) and the fresh verdict's outcome: never carried over
    m._review_due["k"] = stale
    job = m._jobs["k"]
    view = replace(job, status=M.STATUS_ACCEPTED, accept_bp=M.BP, quality_bp=9000, method=M.METHOD_JUDGES)
    m._note_outcome(job, view, decided=True)
    after = m._review_due.get("k")
    assert _no_stale_stage(after, d1["payload_sha256"]), after  # fixZ: dict(previous, ...) kept binding + stage
    assert after is None or after.get("phase") is None
