"""FIX-AC1 H1 (RC4 audit finding H1, carried in the RC5 audits; an owner ruling: a no-journal recovery carries out
ONLY the person's SIGNED decision, through the same 72 h + notice-wait admission as settle()).

RC5 checked that the staged entry's proof is the person's signed decision and its hold, but not that the staged MOVEMENT
is the one that decision leads to: a part pay decision whose staged movement was rewritten into a whole refund (plan,
plan hash and decision hash recomputed: all of them are unkeyed) was carried out; the held-judges wait was checked only
as a lower bound (notice + 72 h), never against the verdict time. Now settle() keeps, beside the proof, this Desk's own
SIGNED statement of the exact movement and the facts it comes from, and a no-journal recovery checks it, works the
movement out again by the live rules, compares it with the ledger's open lock, and waits until
max(verdict time, notice time) + 72 h. Any mismatch, or no statement at all, = nothing moves, held, listed.

Set-up: tests/test_merge_fixAA1_recovery_signed_binding.py (part dispute, Desk-only restart) and
tests/test_merge_fixAA1_recovery_signed_binding_held.py (held judges job k). Every test except the keep guards FAILS on
RC5 (no movement statement is kept; the rewritten movement / the later verdict is not seen). Throwaway keys only.
"""

from __future__ import annotations

import json

import pytest

import test_merge_fixAA1_recovery_signed_binding as A
from roa.economy import market as M
from roa.economy import signed as S

PROOF_KEY = M.PERSON_DECISION_PROOF_KEY
MOVE_KEY = getattr(M, "PERSON_DECISION_MOVEMENT_KEY", "movement")


def _rehash(entry, job_id):
    entry["decision_sha256"] = M.entry_decision_sha256(job_id, entry)


# ------------------------------------------------------------------ part dispute (no journal file)

@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixAC1_h1_the_staged_entry_keeps_this_desks_signed_movement(tmp_path, monkeypatch, outcome):
    world, path, _decided = A._part_cut(tmp_path, monkeypatch, outcome)
    entry = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]["job-1"]
    raw = entry[PROOF_KEY][MOVE_KEY]  # RC5: KeyError (no statement kept)
    signed = S.parse(raw)
    assert signed.domain == S.DOMAIN_RECOVERY_MOVEMENT and signed.signer == world.market.desk_address
    record = signed.record()
    assert record["job_id"] == "job-1" and record["outcome"] == entry["outcome"]
    assert record["plan_sha256"] == entry["plan_sha256"]
    assert record["record_sha256"] == entry[M.PERSON_DECISION_KEY]["record_sha256"]
    asset, units = world.ledger.job_locked("job-1")
    assert record["lock"] == [asset, units]


def test_fixAC1_h1_a_part_pay_rewritten_into_a_refund_moves_nothing(tmp_path, monkeypatch):
    """The signed decision says PAY the accepted part; the staged movement, its plan and every unkeyed hash are rewritten
    into a whole refund. RC5 refunded (it lets a part pay refund); now the movement is not the one this Desk signed."""
    world, path, decided = A._part_cut(tmp_path, monkeypatch, M.PART_PAY)

    def to_refund(raw):
        entry = raw[M.REVIEW_DUE_KEY]["job-1"]
        assert entry["outcome"]["kind"] == "settle"
        entry["outcome"] = {"kind": "refund"}
        entry["plan"] = {"records": [], "incidents": []}
        entry["plan_sha256"] = M.plan_sha256(entry["plan"])
        _rehash(entry, "job-1")

    A._edit_desk(path, to_refund)
    head, balances = world.ledger.head_hash(), A.J._balances(world)
    market = A._restart(world, path, A._plus(decided, 3600))
    for _ in range(2):
        out = market.tick()
        assert "job-1" not in out["recovered"]
        assert world.ledger.head_hash() == head and A.J._balances(world) == balances
    assert world.ledger.job_locked("job-1") is not None
    assert M.RECOVERY_DECISION_REFUSED in A._errors(market)


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixAC1_h1_a_staged_entry_without_the_signed_movement_moves_nothing(tmp_path, monkeypatch, outcome):
    """An entry in the RC5 form (proof without the movement statement, hashes consistent): RC5 moved it; now held."""
    world, path, decided = A._part_cut(tmp_path, monkeypatch, outcome)

    def rc5(raw):
        entry = raw[M.REVIEW_DUE_KEY]["job-1"]
        entry[PROOF_KEY].pop(MOVE_KEY)  # RC5: KeyError (never there)
        _rehash(entry, "job-1")

    A._edit_desk(path, rc5)
    head = world.ledger.head_hash()
    market = A._restart(world, path, A._plus(decided, 3600))
    market.tick()
    assert world.ledger.head_hash() == head and world.ledger.job_locked("job-1") is not None
    assert "signed statement of its movement" in A._errors(market)


def test_fixAC1_h1_a_movement_statement_signed_by_another_key_moves_nothing(tmp_path, monkeypatch):
    from roa.common.testing import throwaway_keypair

    world, path, decided = A._part_cut(tmp_path, monkeypatch, M.PART_PAY)
    other = throwaway_keypair()

    def resign(raw):
        entry = raw[M.REVIEW_DUE_KEY]["job-1"]
        record = S.parse(entry[PROOF_KEY][MOVE_KEY]).record()
        entry[PROOF_KEY][MOVE_KEY] = S.seal(record, S.DOMAIN_RECOVERY_MOVEMENT, other).to_dict()
        _rehash(entry, "job-1")

    A._edit_desk(path, resign)
    head = world.ledger.head_hash()
    market = A._restart(world, path, A._plus(decided, 3600))
    market.tick()
    assert world.ledger.head_hash() == head and world.ledger.job_locked("job-1") is not None
    assert "not signed by this Desk" in A._errors(market)


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixAC1_h1_keep_guard_the_signed_part_movement_is_carried_out(tmp_path, monkeypatch, outcome):
    world, path, decided = A._part_cut(tmp_path, monkeypatch, outcome)
    moment = A._plus(decided, 3600)
    market = A._restart(world, path, moment)
    assert "job-1" in market.tick()["recovered"]
    assert world.ledger.job_locked("job-1") is None and world.ledger.entries[-1].time == moment
