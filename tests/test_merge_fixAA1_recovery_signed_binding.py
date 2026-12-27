"""FIX-AA part 1, finding AA1-1 (RC3 audits review H1 + review H1; an owner ruling 'on a no-journal restart NO money moves
for a person-decided / held job unless a valid Desk person_decision binding names the signed decision and the 72 h
admission passes; a missing or removed binding (incl. RC2-staged plans) = no movement + a person must review note every
start').

RC3 (an earlier candidate tree) gated a no-journal recovery only when the Desk entry's person_decision summary was present,
and trusted that summary as it stood: it was unsigned, outside the entry's decision hash, and an entry without it (RC2-
staged, or the key removed) took the ungated path. Now:
  - the staged entry keeps the PROOF beside the binding (the person's signed decision envelope + the inputs of the hold id
    it signs) and both are inside the entry's decision hash;
  - a binding whose signed time / notice wait / signature does not agree with the signed record moves nothing;
  - an entry with no binding of a job whose Desk lane names a person's decision moves nothing and is noted at EVERY start.

Set-up copied from tests/test_merge_fixZ1_recovery_part_gate.py (defs Desk-only restart, held Rail E part dispute) and
tests/test_merge_fixAA1_recovery_signed_binding_held.py (the held-judges cases). Every test below except the keep guard FAILS on fixZ
(no proof key / RECOVERY_BINDING_MISSING absent / the tampered or binding-less plan moves money). Written on a host without pytest:
NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import json

import pytest

import test_defs_j1_j7 as J
import test_merge_fixI_part_decisions as I
from roa.common.canonical import hash_canonical
from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S

H72 = 72 * 3600
CALL = {M.PART_PAY: "settle", M.PART_REFUND: "refund"}
MISSING = getattr(M, "RECOVERY_BINDING_MISSING", "unless its staged plan is bound to that person's SIGNED decision")
PROOF_KEY = getattr(M, "PERSON_DECISION_PROOF_KEY", "person_decision_proof")


class Cut(BaseException):
    """The process dies here (not an Exception: apply_part_decision's own handler does not catch it)."""


def _cut(*_args, **_kwargs):
    raise Cut()


# ------------------------------------------------------------------ part dispute (no journal file)

def _part_cut(tmp_path, monkeypatch, outcome):
    path = str(tmp_path / "desk.json")
    world, _deadline = I._held(path)
    m = world.market
    decided = world.clock.now
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, CALL[outcome], _cut)
        with pytest.raises(Cut):
            m.apply_part_decision(I._part(m, outcome, decided))
    assert world.ledger.job_locked("job-1") is not None
    return world, path, decided


def _restart(world, path, now):
    world.clock.now = now
    world.market = I._market(world, path)
    assert "job-1" not in world.market._jobs
    return world.market


def _errors(market, job_id="job-1"):
    return " | ".join(error for named, _utc, error in market.overdue_errors() if named == job_id)


def _edit_desk(path, change):
    raw = json.load(open(path, encoding="utf-8"))
    change(raw)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(raw, handle, sort_keys=True)


def _plus(utc, seconds):
    return I._plus(utc, seconds)


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixAA1_1_the_staged_part_plan_keeps_the_signed_decision_and_the_hold_it_names(tmp_path, monkeypatch, outcome):
    world, path, decided = _part_cut(tmp_path, monkeypatch, outcome)
    entry = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]["job-1"]
    binding, proof = entry[M.PERSON_DECISION_KEY], entry[PROOF_KEY]  # fixZ: no proof key
    signed = S.parse(proof["signed"])
    assert signed.payload_sha256 == binding["record_sha256"]
    record = signed.record()
    assert record["outcome"] == outcome and record["decided_utc"] == decided == binding["decided_utc"]
    assert hash_canonical(proof["hold"]) == record["hold_id"]  # the hold the person signed
    # the binding and its proof are inside the entry's decision hash
    assert M.entry_decision_sha256("job-1", entry) == entry["decision_sha256"]
    bare = {key: value for key, value in entry.items() if key not in (M.PERSON_DECISION_KEY, PROOF_KEY)}
    assert M.entry_decision_sha256("job-1", bare) != entry["decision_sha256"]


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixAA1_1_a_removed_binding_moves_nothing_and_is_noted_at_every_start(tmp_path, monkeypatch, outcome):
    """The binding (and proof) removed from the Desk entry: on fixZ the entry no longer reached the admission (it was held
    by the undecided-hold branch with no 'person must review' note of a missing binding)."""
    world, path, decided = _part_cut(tmp_path, monkeypatch, outcome)

    def strip(raw):
        raw[M.REVIEW_DUE_KEY]["job-1"].pop(M.PERSON_DECISION_KEY)
        raw[M.REVIEW_DUE_KEY]["job-1"].pop(PROOF_KEY, None)

    _edit_desk(path, strip)
    head, balances = world.ledger.head_hash(), J._balances(world)
    for _start in range(2):  # every start says it again
        market = _restart(world, path, _plus(decided, 3600))
        for _ in range(2):
            out = market.tick()
            assert "job-1" not in out["recovered"]
            assert world.ledger.head_hash() == head and J._balances(world) == balances
        assert MISSING in _errors(market) and "a person must review" in _errors(market)
        assert any(MISSING in note and "job-1" in note for note in market.replay_notes())
        assert world.ledger.job_locked("job-1") is not None


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixAA1_1_an_rc2_staged_part_plan_with_no_binding_moves_nothing(tmp_path, monkeypatch, outcome):
    """An entry in the RC2 form: no binding, no proof, its decision hash the RC2 one (consistent): held, noted."""
    world, path, decided = _part_cut(tmp_path, monkeypatch, outcome)

    def rc2(raw):
        entry = raw[M.REVIEW_DUE_KEY]["job-1"]
        entry.pop(M.PERSON_DECISION_KEY)
        entry.pop(PROOF_KEY, None)
        entry["decision_sha256"] = M.decision_sha256("job-1", entry["outcome"], entry["plan"], entry["due_utc"],
                                                     entry.get("decided"), entry["payer"])

    _edit_desk(path, rc2)
    head = world.ledger.head_hash()
    market = _restart(world, path, _plus(decided, H72 - 1))
    market.tick()
    assert world.ledger.head_hash() == head and world.ledger.job_locked("job-1") is not None
    assert MISSING in _errors(market)
    assert any(MISSING in note for note in market.replay_notes())


def test_fixAA1_1_a_binding_whose_signed_time_was_moved_later_moves_nothing(tmp_path, monkeypatch):
    """The binding's decided_utc (and the lane's acceptance time) moved one hour later, so that 72 h 30 min after the REAL
    signed time the summary still says 71 h 30 min: fixZ moved the money (it trusted the summary); now the proof (the
    signed record says another time) refuses it."""
    world, path, decided = _part_cut(tmp_path, monkeypatch, M.PART_PAY)
    later = _plus(decided, 3600)

    def move(raw):
        binding = raw[M.REVIEW_DUE_KEY]["job-1"][M.PERSON_DECISION_KEY]
        binding["decided_utc"] = later
        lane = raw[M.JOB_LANES_KEY]["job-1"]
        lane[M.PART_ACCEPTED_KEY] = {binding["record_sha256"]: later}

    _edit_desk(path, move)
    head = world.ledger.head_hash()
    market = _restart(world, path, _plus(decided, H72 + 1800))
    market.tick()
    assert world.ledger.head_hash() == head and world.ledger.job_locked("job-1") is not None
    assert M.RECOVERY_DECISION_REFUSED in _errors(market)


def test_fixAA1_1_a_proof_signed_by_another_key_moves_nothing(tmp_path, monkeypatch):
    world, path, decided = _part_cut(tmp_path, monkeypatch, M.PART_PAY)
    other = throwaway_keypair()

    def swap(raw):
        entry = raw[M.REVIEW_DUE_KEY]["job-1"]
        proof = entry[PROOF_KEY]  # fixZ: KeyError (no proof kept)
        record = S.parse(proof["signed"]).record()
        record["decider"] = other.ss58_address
        proof["signed"] = S.seal(record, M.HOLD_DECISION_DOMAIN, other).to_dict()

    _edit_desk(path, swap)
    head = world.ledger.head_hash()
    market = _restart(world, path, _plus(decided, 3600))
    market.tick()
    assert world.ledger.head_hash() == head and world.ledger.job_locked("job-1") is not None
    assert "signed decision" in _errors(market)


def test_fixAA1_1_keep_guard_the_bound_and_proved_part_plan_is_finished_at_71_59_59(tmp_path, monkeypatch):
    world, path, decided = _part_cut(tmp_path, monkeypatch, M.PART_REFUND)
    moment = _plus(decided, H72 - 1)
    market = _restart(world, path, moment)
    assert "job-1" in market.tick()["recovered"]
    assert world.ledger.job_locked("job-1") is None and world.ledger.entries[-1].time == moment
