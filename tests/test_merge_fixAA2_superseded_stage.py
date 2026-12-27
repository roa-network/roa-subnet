"""FIX-AA part 2, item 3 (RC3 audit review H-2; an owner ruling 'a lapsed unused decision is replaced ONCE',
an owner ruling (the same for part decisions), an owner ruling / FIX-Z1-b person_decision binding): a person's pay/refund decision D1
whose settle() STAGED its plan (phase "staged" + person_decision binding + proof in the Desk entry) and then failed before
the escrow ledger moved (here: the ledger call raises a transient error), lapses at 72 h. The ONE replacement D2 is
taken. On CANDIDATE-RELEASE-3 (an earlier candidate tree roa/economy/market.py):
- apply_part_decision / apply_hold_decision left D1's staged entry in the Desk file;
- _stage_plan took that entry as a retry of the SAME decision: D2 with another outcome was refused for ever ('the staged
  settlement decision no longer matches the job') - the one replacement slot used, the escrow frozen;
- a HOLD_REOPEN replacement kept D1's stage + binding, and _note_outcome (dict(previous, ...)) copied them onto the fresh
  verdict's entry.
Now the replacement's Desk save takes D1's stage, outcome, plan, hashes, binding and proof out (only while the lock is
open and only when the binding names the record that was replaced), settle() reuses a staged plan only for the same
signed record, and _note_outcome never carries an earlier decision's stage, binding or proof.

Every test FAILS on fixZ. This file: PART decisions (set-up copied from tests/test_merge_fixI_part_decisions.py: _held,
_part, held part dispute, Desk file, no journal); held-judges jobs: tests/test_merge_fixAA2_superseded_stage_held.py.
Written on a host without pytest: NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import json

import pytest

import test_merge_fixI_part_decisions as I
from roa.economy import escrow as E
from roa.economy import market as M

CALL = {M.PART_PAY: "settle", M.PART_REFUND: "refund"}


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


# ------------------------------------------------------------------ part disputes (FIX-G / FIX-H G-1)

def _part_staged_then_lapsed(tmp_path, monkeypatch, first):
    path = str(tmp_path / "desk.json")
    world, _deadline = I._held(path)
    m = world.market
    decided = world.clock.now
    head = world.ledger.head_hash()
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, CALL[first], _transient)  # settle() stages D1's plan, then the ledger call fails
        d1 = m.apply_part_decision(I._part(m, first, decided))
    assert world.ledger.head_hash() == head and world.ledger.job_locked("job-1") is not None  # nothing moved
    staged = _entry(path, "job-1")
    assert staged["phase"] == "staged" and staged[M.PERSON_DECISION_KEY]["record_sha256"] == d1["payload_sha256"]
    world.clock.now = M.add_hours(decided, 72)  # D1 has lapsed unused
    m.tick()
    assert world.ledger.head_hash() == head
    return world, path, d1


@pytest.mark.parametrize("first, second", [(M.PART_PAY, M.PART_REFUND), (M.PART_REFUND, M.PART_PAY)])
def test_fixAA2_3_a_part_replacement_takes_the_lapsed_decisions_staged_plan_out_in_its_own_save(
        tmp_path, monkeypatch, first, second):
    world, path, d1 = _part_staged_then_lapsed(tmp_path, monkeypatch, first)
    m = world.market
    with monkeypatch.context() as patch:
        I._failing_settle(patch)  # look at the Desk file the replacement's save wrote (its settle() does not run)
        d2 = m.apply_part_decision(I._part(m, second, world.clock.now, **{M.HOLD_REPLACES_KEY: d1["payload_sha256"]}))
    entry = _entry(path, "job-1")
    assert _no_stale_stage(entry, d1["payload_sha256"]), entry  # fixZ: D1's staged plan + binding kept
    assert m._jobs["job-1"].part_decision_sha256 == d2["payload_sha256"]


@pytest.mark.parametrize("first, second", [(M.PART_PAY, M.PART_REFUND), (M.PART_REFUND, M.PART_PAY)])
def test_fixAA2_3_a_part_replacement_with_another_outcome_settles_once(tmp_path, monkeypatch, first, second):
    world, path, d1 = _part_staged_then_lapsed(tmp_path, monkeypatch, first)
    m = world.market
    # FIX-AA3: the job's overdue row as it stands before D2 (the hold's PART_DISPUTE_HELD tick, D1's failed ledger call):
    # D2's own settle() inside apply_part_decision must add NOTHING to it (a refused settle would update its error/tries)
    rows_before = [row for row in m.overdue_error_rows() if row["job_id"] == "job-1"]
    m.apply_part_decision(I._part(m, second, world.clock.now, **{M.HOLD_REPLACES_KEY: d1["payload_sha256"]}))
    # fixZ: settle() refused ('the staged settlement decision no longer matches the job'), every tick again
    assert world.ledger.job_locked("job-1") is None
    want = M.STATUS_REFUNDED if second == M.PART_REFUND else M.STATUS_SETTLED
    assert m.status("job-1") == want
    assert [row for row in m.overdue_error_rows() if row["job_id"] == "job-1"] == rows_before
    head = world.ledger.head_hash()
    m.tick()
    assert world.ledger.head_hash() == head  # once
    # FIX-AA3: a job closed outside the sweep leaves overdue_errors() at the next sweep (close_overdue_verdicts 'closed
    # elsewhere', DEFS fix5 review L2): after this tick no row of job-1 is left at all (fixZ: the refusal, every tick)
    assert not any(job_id == "job-1" for job_id, _utc, _error in m.overdue_errors())


def test_fixAA2_3_a_staged_plan_naming_a_decision_that_was_never_replaced_is_refused_not_dropped(tmp_path, monkeypatch):
    """Stricter, not weaker: a staged plan whose binding names a record that is NOT the replaced one is never set aside
    by settle(): refused with its own reason (nothing moves, the entry stays). fixZ refused it with another text."""
    world, path, d1 = _part_staged_then_lapsed(tmp_path, monkeypatch, M.PART_PAY)
    m = world.market
    with monkeypatch.context() as patch:
        I._failing_settle(patch)
        m.apply_part_decision(I._part(m, M.PART_REFUND, world.clock.now, **{M.HOLD_REPLACES_KEY: d1["payload_sha256"]}))
    entry = dict(m._review_due.get("job-1") or {"job_id": "job-1", "due_utc": world.clock.now, "kind": "settle",
                                                 "payer": "escrow", "decided": True})
    entry.update(phase="staged", plan={"records": [], "incidents": []}, outcome={"kind": "refund"})
    entry[M.PERSON_DECISION_KEY] = dict(kind="part", outcome=M.PART_REFUND, decided_utc=world.clock.now,
                                        record_sha256="ab" * 32, replaced=False, not_before_utc=None)
    m._review_due["job-1"] = entry
    head = world.ledger.head_hash()
    with pytest.raises(M.MarketError, match="neither the one in force nor the lapsed one"):
        m.settle("job-1")
    assert world.ledger.head_hash() == head and m._review_due["job-1"][M.PERSON_DECISION_KEY]["record_sha256"] == "ab" * 32
