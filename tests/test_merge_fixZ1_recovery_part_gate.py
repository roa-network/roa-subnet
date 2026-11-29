"""FIX-Z part 1, finding Z1-b (RC2 audit review H1; an owner ruling 72 h at use, an owner ruling part decision = same
72 h, an owner ruling only the signed decision ends the hold): the 72-hour part-decision gate on CRASH RECOVERY.

A held Rail E part dispute gets its person's signed decision (PAY_ACCEPTED_PART / REFUND_WHOLE); settle() stages the
plan in the Desk file and the process dies BEFORE the escrow ledger commits (the cut = the ledger call itself). The
restart here is the DEFS restart of a marketplace WITHOUT a journal file (test_defs_j1_j7._restart_market pattern: the
job is not in memory, recover_deadlines finishes the kept plan through _apply_outcome). That recovery now moves the
money ONLY under settle()'s admission (_recovery_admission = _decision_use_problem at the market clock AND, as the
ledger gate, at the ledger's one reading):
  restart at decided + 71:59:59 -> the plan is finished: the lock moves, the ledger entry carries that instant;
  restart at decided + 72:00:00 -> nothing moves, the entry is kept and listed ('too old');
  market clock 71:59:58 but the ledger reads 72:00:00 -> nothing moves (the ledger's reading decides).
And _apply_outcome refuses to move a person-decided plan with no admission at all.

FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): there the staged entry named no decision (PERSON_DECISION_KEY
missing), the restart never finished it at 71:59:59 (it fell into the undecided-hold branch) and at 72:00:00 it listed
the undecided hold, not the lapsed decision; _apply_outcome moved such a plan with no admission. Written on a host
without pytest: NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import json

import pytest

import test_defs_j1_j7 as J
import test_merge_fixI_part_decisions as I
from roa.economy import escrow as E
from roa.economy import market as M

H72 = 72 * 3600
CALL = {M.PART_PAY: "settle", M.PART_REFUND: "refund"}


class Cut(BaseException):
    """The process dies here (not an Exception: apply_part_decision's own handler does not catch it)."""


def _cut(*_args, **_kwargs):
    raise Cut()


def _decided_then_cut(tmp_path, monkeypatch, outcome):
    """Held part dispute (no journal file: Desk file + in-memory ledger), the person's decision taken at the clock; the
    settlement's plan is staged in the Desk file and the process dies AT the ledger call (nothing committed)."""
    path = str(tmp_path / "desk.json")
    world, _deadline = I._held(path)
    m = world.market
    decided = world.clock.now
    head, balances = world.ledger.head_hash(), J._balances(world)
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, CALL[outcome], _cut)
        with pytest.raises(Cut):
            m.apply_part_decision(I._part(m, outcome, decided))
    assert world.ledger.head_hash() == head and J._balances(world) == balances  # nothing committed
    assert world.ledger.job_locked("job-1") is not None
    saved = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]["job-1"]
    assert saved["phase"] == "staged" and saved["plan"] is not None
    binding = saved[M.PERSON_DECISION_KEY]  # FIX-Z1-b: the staged plan names the decision it executes
    assert binding["kind"] == "part" and binding["outcome"] == outcome and binding["decided_utc"] == decided
    return world, path, decided


def _restart(world, path, now):
    """A restart of the no-journal marketplace: the job is not in memory, only the Desk file's kept entry is."""
    world.clock.now = now
    world.market = I._market(world, path)
    assert "job-1" not in world.market._jobs
    return world.market


def _errors(market):
    return " | ".join(error for job_id, _utc, error in market.overdue_errors() if job_id == "job-1")


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixZ1_recovery_at_71_59_59_finishes_the_decided_plan_at_that_instant(tmp_path, monkeypatch, outcome):
    world, path, decided = _decided_then_cut(tmp_path, monkeypatch, outcome)
    moment = I._plus(decided, H72 - 1)
    market = _restart(world, path, moment)
    bob = world.ledger.balance(E.party(world.addr("bob")), "TAO")
    ann = I._ann(world)
    out = market.tick()
    assert "job-1" in out["recovered"]
    assert world.ledger.job_locked("job-1") is None  # the lock moved, once
    close = world.ledger.entries[-1]
    assert close.ref.get("job_id") == "job-1" and close.time == moment  # the admitted reading is the entry's time
    assert close.kind == (E.KIND_REFUND if outcome == M.PART_REFUND else E.KIND_SETTLE)
    if outcome == M.PART_PAY:
        assert world.ledger.balance(E.party(world.addr("bob")), "TAO") > bob  # the payer-accepted part is paid
    else:
        assert I._ann(world) > ann  # the whole held amount back to the payer
    head = world.ledger.head_hash()
    market.tick()  # idempotent: never moved twice
    assert world.ledger.head_hash() == head


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixZ1_recovery_at_72_00_00_moves_nothing_and_lists_the_lapsed_decision(tmp_path, monkeypatch, outcome):
    world, path, decided = _decided_then_cut(tmp_path, monkeypatch, outcome)
    market = _restart(world, path, I._plus(decided, H72))
    head, balances, desk = world.ledger.head_hash(), J._balances(world), open(path, "rb").read()
    for _ in range(2):
        out = market.tick()
        assert "job-1" not in out["recovered"]
        assert world.ledger.head_hash() == head and J._balances(world) == balances
        assert world.ledger.job_locked("job-1") is not None
        assert M.RECOVERY_DECISION_REFUSED in _errors(market) and "too old" in _errors(market)
    assert json.loads(open(path, "rb").read())[M.REVIEW_DUE_KEY]["job-1"] == json.loads(desk)[M.REVIEW_DUE_KEY]["job-1"]


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixZ1_recovery_ledger_reading_decides_not_the_market_clock(tmp_path, monkeypatch, outcome):
    world, path, decided = _decided_then_cut(tmp_path, monkeypatch, outcome)
    market = _restart(world, path, I._plus(decided, H72 - 2))  # the early check passes at 71:59:58
    world.ledger._clock = lambda: I._plus(decided, H72)  # the ledger's own reading: exactly 72:00:00
    head, balances = world.ledger.head_hash(), J._balances(world)
    market.tick()
    assert world.ledger.head_hash() == head and J._balances(world) == balances
    assert world.ledger.job_locked("job-1") is not None
    assert "too old" in _errors(market)
    world.ledger._clock = world.clock


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixZ1_apply_outcome_never_moves_a_person_decided_plan_without_its_admission(tmp_path, monkeypatch, outcome):
    world, path, decided = _decided_then_cut(tmp_path, monkeypatch, outcome)
    market = _restart(world, path, I._plus(decided, 3600))
    entry = market._review_due["job-1"]
    head = world.ledger.head_hash()
    with pytest.raises(M.MarketError, match="no admission was asked"):
        market._apply_outcome("job-1", entry)
    assert world.ledger.head_hash() == head and world.ledger.job_locked("job-1") is not None


def test_fixZ1_recovery_refuses_a_decision_the_desk_lane_does_not_name(tmp_path, monkeypatch):
    """The kept entry names a decision record the Desk lane never took (PART_ACCEPTED_KEY): nothing moves."""
    world, path, decided = _decided_then_cut(tmp_path, monkeypatch, M.PART_PAY)
    raw = json.load(open(path, encoding="utf-8"))
    raw[M.REVIEW_DUE_KEY]["job-1"][M.PERSON_DECISION_KEY]["record_sha256"] = "ab" * 32
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(raw, handle, sort_keys=True)
    market = _restart(world, path, I._plus(decided, 3600))
    head = world.ledger.head_hash()
    market.tick()
    assert world.ledger.head_hash() == head and world.ledger.job_locked("job-1") is not None
    assert "does not name this decision" in _errors(market)
