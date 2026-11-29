"""DEFS r18j: an owner ruling (structural problems freeze ALL money moves) at the ledger gate, and an owner ruling (one held
job never stops other work).

r18i asked _structural_problems() at the entrance of recover_deadlines(), post_job() and require_activation() only. The
in-memory sweeps of tick() (auto_accept, _expire_isolated, close_overdue_verdicts) and direct calls on the ledger still
moved the money of jobs posted before the problem appeared. r18j: the ledger gate (_ledger_gate) refuses every ledger
entry of any kind (an owner ruling) while the marketplace (live, or on a named network) lists a structural
problem.

The structural problem is put in place AFTER the jobs are posted by replacing Marketplace._structural_problems for the
test (monkeypatch): the gate's wiring is what is tested, not one particular problem (each problem is pinned by the
r18h/r18i tests). Every name used exists on r18i, so a must-fail run on r18i fails per test, not at import.

    1  MUST-FAIL on r18i, one per sweep: expiry (+ a direct ledger call), silence (J2 refund), overdue verdict
    2  CONTROL: the same steps with no structural problem move the money (the tests above are not vacuous)
    3  COVERAGE (an owner ruling): one held job freezes only itself; another job's expiry is refunded on a named marketplace
    4  CONTROL: an unnamed, non-live marketplace (unit tests, the demo) is outside the activation gate, as before
    5  MUST-FAIL on r18i (an owner ruling): a deposit is refused too
"""

from __future__ import annotations

import pytest

from _eco_util import make_world
from roa.common.testing import throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from test_defs_j1_j7 import (
    TAO,
    _cold_restart_council,
    _delivered,
    _disk_world,
    _seed_delivered,
    _short_job,
)
from test_defs_r18h import _bytes, _testnet, _two_jobs_one_held

PROBLEM = "a structural problem put in place by the test"


def _named_world(tmp_path):
    """A testnet marketplace built from its network file, with a durable ledger and a migrated Desk file: no
    structural problem, so it takes jobs."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    world, desk, ledger = _disk_world(tmp_path)
    council = throwaway_keypair()
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    if world.market._desk_schema is None:
        world.market.migrate_legacy_desk()
    assert world.market._structural_problems() == []
    return world, desk, ledger


def _structural(monkeypatch):
    monkeypatch.setattr(M.Marketplace, "_structural_problems", lambda self: [PROBLEM])


def _listed(world, job_id):
    return any(job == job_id and "#11028" in error for job, _utc, error in world.market.overdue_errors())


def _expiry_due(tmp_path):
    world, desk, ledger = _named_world(tmp_path)
    deadline = _short_job(world, "job-d")
    world.clock.now = M.add_hours(deadline, 1)
    return world, ledger


def _j2_due(tmp_path):
    """A seeded task, delivered, whose requester becomes a member before silence turns its key: the silence sweep
    (auto_accept) refunds the Treasury's lock (J2)."""
    world, desk, ledger = _named_world(tmp_path)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    _seed_delivered(world)
    members = world.market._members

    class Joined:  # the requester joins after the post
        def __contains__(self, address):
            return address == world.addr("requester") or address in members

        def __iter__(self):
            return iter(members)

        def __getattr__(self, name):
            return getattr(members, name)

    world.market._members = Joined()
    world.clock.now = M.add_hours(world.market._jobs["seed-1"].delivered_utc, world.params.accept_hours)
    return world, ledger


def _overdue_due(tmp_path):
    """A payer job delivered on the judges' check with no mark: at delivery + accept window + verdict due time the
    overdue sweep (close_overdue_verdicts) settles it with no credit."""
    world, desk, ledger = _named_world(tmp_path)
    _delivered(world, "job-v", check=M.CHECK_JUDGES)
    delivered = world.market._jobs["job-v"].delivered_utc
    world.clock.now = M.add_hours(delivered, world.params.accept_hours + DEF.VERDICT_DUE_HOURS)
    return world, ledger


# ------------------------------------------------------------------ 1: every money sweep is frozen (MUST-FAIL on r18i)

def test_r18j_1_a_structural_problem_freezes_the_expiry_refund_and_a_direct_ledger_refund(tmp_path, monkeypatch):
    """MUST-FAIL on r18i (an owner ruling; operator-verified gap, review V18I H). An awarded payer job passes its deadline
    after a structural problem appeared. r18i: _expire_isolated() refunded it (the gate refused only collisions and an
    owed Desk flush), and a direct ledger.refund() would have gone through too. r18j: no entry, the ledger file byte
    for byte, the lock open, the job listed with the ruling."""
    world, ledger = _expiry_due(tmp_path)
    _structural(monkeypatch)
    book, entries = _bytes(ledger), len(world.ledger.entries)
    world.market.tick()
    assert world.ledger.job_locked("job-d") is not None  # r18i: None (refunded)
    assert world.market.status("job-d") == M.STATUS_AWARDED
    assert _listed(world, "job-d")
    with pytest.raises(E.EscrowError, match="#11028"):
        world.ledger.refund("job-d", note="a direct call")
    assert len(world.ledger.entries) == entries and _bytes(ledger) == book


def test_r18j_1_a_structural_problem_freezes_the_silence_sweep_j2_refund(tmp_path, monkeypatch):
    """MUST-FAIL on r18i (an owner ruling). The silence sweep's J2 refund of a seeded task whose requester became a
    member. r18i: auto_accept() refunded the Treasury's lock while the structural problem was listed. r18j: refused at
    the ledger gate, the lock open, the job listed; the sweep tries again on the next tick."""
    world, ledger = _j2_due(tmp_path)
    _structural(monkeypatch)
    book = _bytes(ledger)
    world.market.auto_accept()
    assert world.ledger.job_locked("seed-1") is not None  # r18i: None (refunded)
    assert world.market.status("seed-1") != M.STATUS_REFUNDED
    assert _listed(world, "seed-1") and _bytes(ledger) == book


def test_r18j_1_a_structural_problem_freezes_the_overdue_verdict_settlement(tmp_path, monkeypatch):
    """MUST-FAIL on r18i (an owner ruling). The overdue-verdict sweep settles a silence-accepted payer job with no
    mark. r18i: close_overdue_verdicts() settled it while the structural problem was listed. r18j: refused at the
    ledger gate, the job not settled (the sweep undoes its own state), the lock open, the job listed."""
    world, ledger = _overdue_due(tmp_path)
    _structural(monkeypatch)
    book = _bytes(ledger)
    assert world.market.close_overdue_verdicts() == []  # r18i: ["job-v"]
    assert world.ledger.job_locked("job-v") is not None
    assert world.market.status("job-v") != M.STATUS_SETTLED
    assert _listed(world, "job-v") and _bytes(ledger) == book


# ------------------------------------------------------------------ 2: controls (the same steps move money when clean)

def test_r18j_2_control_with_no_structural_problem_every_sweep_moves_the_money(tmp_path):
    """CONTROL (passes on r18i and r18j). The three setups above with no structural problem: the expiry refunds, the
    silence sweep refunds the J2 task, the overdue sweep settles. Shows the freezes in 1 come from the gate."""
    world, _ledger = _expiry_due(tmp_path / "expiry")
    world.market.tick()
    assert world.ledger.job_locked("job-d") is None and world.market.status("job-d") == M.STATUS_REFUNDED
    world, _ledger = _j2_due(tmp_path / "j2")
    assert world.market.auto_accept() == ["seed-1"]
    assert world.ledger.job_locked("seed-1") is None and world.market.status("seed-1") == M.STATUS_REFUNDED
    world, _ledger = _overdue_due(tmp_path / "overdue")
    assert world.market.close_overdue_verdicts() == ["job-v"]
    assert world.ledger.job_locked("job-v") is None and world.market.status("job-v") == M.STATUS_SETTLED


# ------------------------------------------------------------------ 3: one held job freezes only itself (an owner ruling)

def test_r18j_3_one_held_job_does_not_freeze_another_jobs_expiry_at_the_gate(tmp_path):
    """COVERAGE (an owner ruling; passes on r18i too). job-o is held for a person (decision signed for another
    network): a per-job problem, not structural. The ledger gate lets a new job's lock and its expiry refund
    through; job-o stays locked."""
    world, desk, ledger, council, _due = _two_jobs_one_held(tmp_path)
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    assert world.market._structural_problems() == [] and list(world.market.held_job_problems()) == ["job-o"]
    deadline = _short_job(world, "job-d")
    world.clock.now = M.add_hours(deadline, 1)
    world.market.tick()
    assert world.ledger.job_locked("job-d") is None and world.market.status("job-d") == M.STATUS_REFUNDED
    assert world.ledger.job_locked("job-o") is not None


# ------------------------------------------------------------------ 4: the unnamed, non-live exemption is unchanged

def test_r18j_4_an_unnamed_non_live_marketplace_is_outside_the_gate_as_before(monkeypatch):
    """CONTROL (passes on r18i and r18j). The activation gate never applied to a marketplace with no network name that
    is not live (require_activation says so); r18j keeps that scope at the ledger gate."""
    world = make_world()
    deadline = _short_job(world, "job-d")
    _structural(monkeypatch)
    world.clock.now = M.add_hours(deadline, 1)
    world.market.tick()
    assert world.ledger.job_locked("job-d") is None and world.market.status("job-d") == M.STATUS_REFUNDED


def test_r18j_5_a_structural_problem_freezes_a_deposit_as_well(tmp_path, monkeypatch):
    """MUST-FAIL on r18i and on the first r18j draft (an owner ruling, Q1: a structural problem freezes ALL money
    moves, also deposits, withdrawals, transfers, conversions and spends). r18i: the deposit is entered. Now: refused,
    the ledger book is unchanged on disk and the refusal names the rulings."""
    world, _desk, ledger = _named_world(tmp_path)
    _structural(monkeypatch)
    book = _bytes(ledger)
    with pytest.raises(E.EscrowError, match="#11028"):  # defs r18k (review V18J L): the ledger's own refusal
        world.fund("ann", 3)
    assert _bytes(ledger) == book
