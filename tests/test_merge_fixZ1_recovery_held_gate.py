"""FIX-Z part 1, finding Z1-b, the HELD-JUDGES equivalent (RC2 audit review H1; an owner ruling,
an owner ruling 72 h at use, an owner ruling notice wait).

Job k held for a person (r5._held: verdict recovered, notice past the cutoff); the person's signed decision (pay, or
refund on a refusing mark) is taken; after the notice wait settle() stages the plan and the process dies AT the escrow
ledger call (nothing committed). A journaled start replays job k into memory (then settle() and its _movement_gate
decide, as before). The recovery path review H1 names is the one for a job NOT in memory (recover_deadlines ->
_apply_outcome: a marketplace with no journal file, or a tick before replay_journal): it is reached here by taking the
replayed job out of memory after the start, which leaves exactly the Desk file's kept entry, as that recovery sees it.
  recovery at 71:59:59 after the signed time (r5f.USE_LAST) -> the plan is finished: the lock moves at that instant;
  recovery at exactly 72:00:00 (r5f.USE_MARK)              -> nothing moves, the entry is kept and listed ('too old');
  recovery before the notice wait ended                     -> nothing moves.

FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): there recover_deadlines handed the kept plan to _apply_outcome
with no admission (no close_kw): the lock moved at 72:00:00 and inside the notice wait. Written on a host without
pytest: NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import pytest

import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
import test_judges_v15r5f as r5f
from roa.economy import escrow as E
from roa.economy import market as M

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round (as test_judges_v15r5i)
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer), as test_judges_v15r5i
ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open
end_every_process = s1c.end_every_process
configured = r5.configured  # every marketplace here starts with r5.PERSON as its decision signer

CALL = {M.HOLD_PAY: "settle", M.HOLD_REFUND: "refund"}
NOTICE_END = "2026-11-24T00:00:01Z"  # the notice of the held job (r4.TOO_LATE) + 72 hours (test_judges_v15r5i)
INSIDE = "2026-11-24T00:00:00Z"      # one second before it


def _decided_then_cut(tmp_path, monkeypatch, outcome):
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    m = w.market
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], outcome))  # signed r5.DECIDED, taken at 12:30
    w.clock.now = r5.SETTLE_AFTER  # after the notice wait: settle() passes every early rule
    head = w.ledger.head_hash()
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, CALL[outcome], s1c._die)
        with pytest.raises(s1c.PowerCut):
            m.settle("k")
    assert w.ledger.head_hash() == head and w.ledger.job_locked("k") is not None  # nothing committed
    return host


def _recovering(host, now):
    new = host.boot(r5.SETTLE_AFTER)
    m = new.market
    entry = m._review_due["k"]
    assert entry["phase"] == "staged" and entry["plan"] is not None
    binding = entry[M.PERSON_DECISION_KEY]  # FIX-Z1-b: the kept plan names the person's decision it executes
    assert binding["kind"] == "hold" and binding["decided_utc"] == r5.DECIDED
    assert binding["not_before_utc"] == NOTICE_END
    m._jobs.pop("k")  # the recovery's view: only the Desk file's kept entry (see the module docstring)
    new.clock.now = now
    return new


def _errors(market):
    return " | ".join(error for job_id, _utc, error in market.overdue_errors() if job_id == "k")


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixZ1_held_recovery_at_72_00_00_moves_nothing(tmp_path, monkeypatch, configured, outcome):
    host = _decided_then_cut(tmp_path, monkeypatch, outcome)
    new = _recovering(host, r5f.USE_MARK)
    head = new.ledger.head_hash()
    for _ in range(2):
        new.market.recover_deadlines()
        assert new.ledger.head_hash() == head and new.ledger.job_locked("k") is not None
        assert M.RECOVERY_DECISION_REFUSED in _errors(new.market) and "too old" in _errors(new.market)
    assert "k" in new.market._review_due  # kept, never dropped


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixZ1_held_recovery_at_71_59_59_moves_at_that_instant(tmp_path, monkeypatch, configured, outcome):
    host = _decided_then_cut(tmp_path, monkeypatch, outcome)
    new = _recovering(host, r5f.USE_LAST)
    new.market.recover_deadlines()
    assert new.ledger.job_locked("k") is None
    close = next(entry for entry in reversed(new.ledger.entries) if entry.ref.get("job_id") == "k")
    assert close.time == r5f.USE_LAST
    assert close.kind == (E.KIND_REFUND if outcome == M.HOLD_REFUND else E.KIND_SETTLE)


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixZ1_held_recovery_inside_the_notice_wait_moves_nothing(tmp_path, monkeypatch, configured, outcome):
    host = _decided_then_cut(tmp_path, monkeypatch, outcome)
    new = _recovering(host, r5f.USE_LAST)
    new.clock.now = INSIDE  # the clock went back inside the notice wait (the decision itself is not future-dated)
    head = new.ledger.head_hash()
    new.market.recover_deadlines()
    assert new.ledger.head_hash() == head and new.ledger.job_locked("k") is not None
    assert "from the notice of its verdict" in _errors(new.market)


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixZ1_held_recovery_ledger_reading_decides(tmp_path, monkeypatch, configured, outcome):
    host = _decided_then_cut(tmp_path, monkeypatch, outcome)
    new = _recovering(host, "2026-11-26T11:59:58Z")  # the early check passes
    new.ledger._clock = lambda: r5f.USE_MARK  # the ledger's own reading: exactly 72:00:00
    head = new.ledger.head_hash()
    new.market.recover_deadlines()
    assert new.ledger.head_hash() == head and new.ledger.job_locked("k") is not None
    assert "too old" in _errors(new.market)
    new.ledger._clock = new.clock
