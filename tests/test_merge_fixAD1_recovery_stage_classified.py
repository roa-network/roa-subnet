"""FIX-AD1 H1: a restart recovery (the job not in memory) moves money from a STAGED plan only when that plan is classified
by a signature.

On CANDIDATE-RELEASE-6 the person-decision path of recover_deadlines was entered only when the unsigned Desk entry named
the decision (its binding), and the fallback hold only when the unsigned Desk lane still showed it. With BOTH gone, the
staged plan of a person's decision took the ordinary path and moved the lock with no admission at all. Now settle()
keeps, beside every plan it stages with no person's decision, this Desk's own signed classification of it
(stage_class: "no person decision", job, kind, due time, decided flag, outcome, plan hash, payer, open lock); a staged
plan with neither a person's binding nor that classification moves nothing (held, listed every tick, noted every start).

Set-ups: tests/test_defs_j1_j7.py test_fix10_l1 (an ordinary plain settle staged, the ledger call failed, Desk-only
restart) and tests/test_merge_fixAA1_recovery_signed_binding_held.py (held judges job k, the recovery view of a
journaled host with the job out of memory). Every test except the keep guards FAILS on RC6 (no classification is kept;
the unclassified plan moves). Throwaway keys only. Written on a host without pytest: the test server decides.
"""

from __future__ import annotations

import json

import pytest

import test_defs_j1_j7 as J
import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
import test_judges_v15r5f as r5f
import test_merge_fixAA1_recovery_signed_binding_held as AH
from _eco_util import TAO, make_world
from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round (as the held-judges set-up)
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
ROA_JUDGES_OPEN_CATEGORIES = True  # conftest: the judges' Host (s1c) with category code/1 open
end_every_process = s1c.end_every_process
configured = r5.configured

STAGE_KEY = M.STAGE_CLASS_KEY  # FIX-AE1 (review L): hard reference, no fallback that could mask a renamed constant
MISSING = M.STAGE_CLASS_MISSING


def _errors(market, job_id):
    return " | ".join(error for named, _utc, error in market.overdue_errors() if named == job_id)


# ------------------------------------------------------------------ an ordinary staged settle (no journal file)

def _ordinary_staged(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = J._restart_market(world, path)
    J._plain_accepted(world)
    # This module runs the real 72 hour appeal hold (V15R3_RULES): settle() is reached, as on the live path, only
    # once the appeal window of the judges' verdict has closed.
    world.clock.now = M.add_hours(world.clock.now, M.APPEAL_WINDOW_HOURS)

    def no_price(*args, **kwargs):
        raise E.EscrowError("no price, no settle")

    with monkeypatch.context() as patch:
        patch.setattr(world.ledger, "settle", no_price)
        with pytest.raises(M.MarketError, match="could not be settled"):
            world.market.settle("job-p")
    entry = J._desk(path)[M.REVIEW_DUE_KEY]["job-p"]
    assert entry["kind"] == "settle" and entry["phase"] == "staged"
    assert world.ledger.job_locked("job-p") is not None
    return world, path, entry


def _edit(path, change):
    raw = json.load(open(path, encoding="utf-8"))
    change(raw[M.REVIEW_DUE_KEY]["job-p"])
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(raw, handle, sort_keys=True)


def test_fixAD1_h1_an_ordinary_staged_plan_keeps_this_desks_signed_classification(tmp_path, monkeypatch):
    world, _path, entry = _ordinary_staged(tmp_path, monkeypatch)
    signed = S.parse(entry[STAGE_KEY])  # RC6: KeyError (no classification kept)
    assert signed.domain == S.DOMAIN_RECOVERY_STAGE and signed.signer == world.market.desk_address
    record = signed.record()
    assert record["person_decision"] is False and record["job_id"] == "job-p"
    assert record["outcome"] == entry["outcome"] and record["plan_sha256"] == entry["plan_sha256"]
    assert record["payer"] == entry["payer"] and record["kind"] == entry["kind"]
    asset, units = world.ledger.job_locked("job-p")
    assert record["lock"] == [asset, units]
    assert M.entry_decision_sha256("job-p", entry) == entry["decision_sha256"]  # the ordinary hash is unchanged


def test_fixAD1_h1_an_ordinary_staged_plan_without_its_classification_moves_nothing(tmp_path, monkeypatch):
    """RC6 finished it (no signed classification was asked)."""
    world, path, _entry = _ordinary_staged(tmp_path, monkeypatch)
    _edit(path, lambda entry: entry.pop(STAGE_KEY, None))
    balances = J._balances(world)
    for _start in range(2):  # every start says it again
        world.market = J._restart_market(world, path)
        head = world.ledger.head_hash()
        for _ in range(2):
            assert "job-p" not in world.market.tick()["recovered"]
            assert world.ledger.head_hash() == head and J._balances(world) == balances
        assert MISSING in _errors(world.market, "job-p") and "a person must review" in _errors(world.market, "job-p")
        assert any(MISSING in note and "job-p" in note for note in world.market.replay_notes())
        assert world.ledger.job_locked("job-p") is not None and "job-p" in world.market._review_due  # kept


def test_fixAD1_h1_a_classification_signed_by_another_key_moves_nothing(tmp_path, monkeypatch):
    world, path, _entry = _ordinary_staged(tmp_path, monkeypatch)
    other = throwaway_keypair()

    def resign(entry):
        record = S.parse(entry[STAGE_KEY]).record()
        entry[STAGE_KEY] = S.seal(record, S.DOMAIN_RECOVERY_STAGE, other).to_dict()

    _edit(path, resign)
    world.market = J._restart_market(world, path)
    head = world.ledger.head_hash()
    world.market.tick()
    assert world.ledger.head_hash() == head and world.ledger.job_locked("job-p") is not None
    assert "not signed by this Desk" in _errors(world.market, "job-p")


def test_fixAD1_h1_keep_guard_a_classified_ordinary_plan_is_finished_after_a_restart(tmp_path, monkeypatch):
    world, path, entry = _ordinary_staged(tmp_path, monkeypatch)
    world.market = J._restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-p"] and world.market.overdue_errors() == []
    close = world.market._ledger_close("job-p")
    assert world.ledger.job_locked("job-p") is None and close.kind == E.KIND_SETTLE
    assert close.ref["gross_units"] == 2 * TAO
    assert close.note == "settlement finished after a restart plan=" + entry["plan_sha256"]


# ------------------------------------------------------------------ a person's decision with every unsigned sign removed

def _strip_every_unsigned_sign(market, job_id):
    """The Desk entry loses the person's binding and proof (its unkeyed decision hash recomputed in the ordinary form) AND
    the Desk lane loses every key that names a person's decision on the job: nothing unsigned says 'a person decided'."""
    entry = market._review_due[job_id]
    entry.pop(M.PERSON_DECISION_KEY, None)
    entry.pop(M.PERSON_DECISION_PROOF_KEY, None)
    entry["decision_sha256"] = M.decision_sha256(job_id, entry["outcome"], entry["plan"], entry["due_utc"],
                                                 entry.get("decided"), entry["payer"])
    lane = market._job_lanes.get(job_id)
    if lane is not None:
        for key in (M.HOLD_DECISION_KEY, M.HOLD_LAPSED_KEY, M.PART_ACCEPTED_KEY, M.HOLD_ACCEPTED_KEY):
            lane.pop(key, None)
    assert not market._person_decided_lane(job_id)


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixAD1_h1_a_held_decision_with_binding_and_lane_keys_removed_moves_nothing(tmp_path, monkeypatch, configured,
                                                                                    outcome):
    """RC6: with the binding, the proof and the lane keys all removed the plan took the ordinary path and the lock moved
    (no admission, no wait). Now: no signed classification = held."""
    host = AH._held_cut(tmp_path, monkeypatch, outcome)
    new = AH._held_recovering(host, r5f.USE_LAST)
    _strip_every_unsigned_sign(new.market, "k")
    head = new.ledger.head_hash()
    for _ in range(2):
        new.market.recover_deadlines()
        assert new.ledger.head_hash() == head and new.ledger.job_locked("k") is not None
    assert MISSING in _errors(new.market, "k")
    assert any(MISSING in note and "job k" in note for note in new.market.replay_notes())
    assert "k" in new.market._review_due  # kept, never dropped


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixAD1_h1_keep_guard_the_bound_held_decision_still_moves_by_its_admission(tmp_path, monkeypatch, configured,
                                                                                    outcome):
    host = AH._held_cut(tmp_path, monkeypatch, outcome)
    new = AH._held_recovering(host, r5f.USE_LAST)
    entry = new.market._review_due["k"]
    assert M.PERSON_DECISION_KEY in entry and STAGE_KEY not in entry  # a person's plan carries no ordinary classification
    new.market.recover_deadlines()
    assert new.ledger.job_locked("k") is None
