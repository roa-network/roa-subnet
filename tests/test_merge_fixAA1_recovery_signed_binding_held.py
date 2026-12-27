"""FIX-AA part 1, finding AA1-1, the HELD-JUDGES cases (RC3 audits review H1 + review H1; an owner ruling). See
tests/test_merge_fixAA1_recovery_signed_binding.py for the rule. Set-up copied from
tests/test_merge_fixZ1_recovery_held_gate.py (judges Host; job k held for a person; the person's signed decision; settle()
stages the plan and the process dies AT the escrow ledger call; the no-journal recovery view is reached by taking the
replayed job out of memory after the start). Both tests FAIL on fixZ (the binding-less RC2-form plan moved the lock; the
summary's notice-wait end was trusted). Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json

import pytest

import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
import test_judges_v15r5f as r5f
from roa.economy import escrow as E
from roa.economy import market as M

CALL = {M.HOLD_PAY: "settle", M.HOLD_REFUND: "refund"}
MISSING = getattr(M, "RECOVERY_BINDING_MISSING", "unless its staged plan is bound to that person's SIGNED decision")
PROOF_KEY = getattr(M, "PERSON_DECISION_PROOF_KEY", "person_decision_proof")

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round (as test_merge_fixZ1_recovery_held_gate)
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M): the judges' Host (s1c) with category code/1 open
end_every_process = s1c.end_every_process
configured = r5.configured


def _errors(market, job_id):
    return " | ".join(error for named, _utc, error in market.overdue_errors() if named == job_id)


# ------------------------------------------------------------------ held-judges job k (the recovery view of a journaled host)

def _held_cut(tmp_path, monkeypatch, outcome):
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    m = w.market
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], outcome))
    w.clock.now = r5.SETTLE_AFTER
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, CALL[outcome], s1c._die)
        with pytest.raises(s1c.PowerCut):
            m.settle("k")
    assert w.ledger.job_locked("k") is not None
    return host


def _held_recovering(host, now):
    new = host.boot(r5.SETTLE_AFTER)
    new.market._jobs.pop("k")  # the no-journal recovery view (tests/test_merge_fixZ1_recovery_held_gate.py)
    new.clock.now = now
    return new


def _edit_host_desk(host, change):
    raw = json.loads(host.desk.read_text())
    change(raw)
    host.desk.write_text(json.dumps(raw, sort_keys=True))


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixAA1_1_held_an_rc2_staged_plan_with_no_binding_moves_nothing(tmp_path, monkeypatch, configured, outcome):
    """fixZ: the RC2-form entry (no binding) took the ungated path and moved the lock."""
    host = _held_cut(tmp_path, monkeypatch, outcome)

    def rc2(raw):
        entry = raw[M.REVIEW_DUE_KEY]["k"]
        entry.pop(M.PERSON_DECISION_KEY)
        entry.pop(PROOF_KEY, None)
        entry["decision_sha256"] = M.decision_sha256("k", entry["outcome"], entry["plan"], entry["due_utc"],
                                                     entry.get("decided"), entry["payer"])

    _edit_host_desk(host, rc2)
    new = _held_recovering(host, r5f.USE_LAST)
    head = new.ledger.head_hash()
    for _ in range(2):
        new.market.recover_deadlines()
        assert new.ledger.head_hash() == head and new.ledger.job_locked("k") is not None
    assert MISSING in _errors(new.market, "k")
    assert any(MISSING in note and "job k" in note for note in new.market.replay_notes())
    assert "k" in new.market._review_due  # kept, never dropped


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixAA1_1_held_a_notice_wait_end_moved_earlier_moves_nothing_inside_the_wait(tmp_path, monkeypatch, configured,
                                                                                       outcome):
    """The binding's not_before_utc moved before the real end of the notice wait: fixZ moved the money inside the wait
    (it trusted the summary); now the signed notice (in the hold id the person signed) refuses it."""
    host = _held_cut(tmp_path, monkeypatch, outcome)
    inside = "2026-11-24T00:00:00Z"  # one second before the notice + 72 hours (test_merge_fixZ1_recovery_held_gate)

    def earlier(raw):
        raw[M.REVIEW_DUE_KEY]["k"][M.PERSON_DECISION_KEY]["not_before_utc"] = "2026-11-23T00:00:00Z"

    _edit_host_desk(host, earlier)
    new = _held_recovering(host, inside)
    head = new.ledger.head_hash()
    new.market.recover_deadlines()
    assert new.ledger.head_hash() == head and new.ledger.job_locked("k") is not None
    assert M.RECOVERY_DECISION_REFUSED in _errors(new.market, "k")
