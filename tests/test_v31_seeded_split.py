"""v3.1 (BUILD-NOTES item 1): a seeded task pays its drawn suppliers by rank.

Plan (economy, Lane B): each seeded task goes to 3 suppliers drawn by public randomness;
credit = r x q x rank share, rank shares 0.6 / 0.3 / 0.1 by panel score, so a task never
pays more than r in total. This build pays results at or above the quality gate [A].
"""

from __future__ import annotations

from fractions import Fraction

import pytest

from _eco_util import H, TAO, make_world
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import pipeline as PL
from roa.common.testing import throwaway_keypair
from roa.economy.params import BP, launch_params

NAMES = ("ann", "bob", "cy", "dee")


def _task(budget_tao: int = 2):
    world = make_world(names=NAMES)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 20 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job("seed-1", budget_tao))
    for name in ("bob", "cy", "dee"):
        world.market.bid(world.bid(name, "seed-1"))
    name_of = {world.addr(name): name for name in NAMES}
    draw = [name_of[hotkey] for hotkey, _ in world.market.seed_draw("seed-1")]
    world.award_to("desk", "seed-1", draw[0])
    world.market.deliver(world.delivery(draw[0], "seed-1"))
    return world, draw


def _expected(r: int, quality: int, share: int) -> int:
    return M._round_half_up(Fraction(r * quality * share, BP * BP))


def test_three_results_are_paid_by_rank_and_never_more_than_r() -> None:
    world, draw = _task()
    lead, second, third = draw
    for name in (second, third):
        world.market.seed_codeliver(world.delivery(name, "seed-1"))
    world.market.verdict("seed-1", 8000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    world.market.seed_coverdict("seed-1", world.addr(second), 9500, H)  # the best result ranks first
    world.market.seed_coverdict("seed-1", world.addr(third), 6000, H)
    settled = world.market.settle("seed-1")
    assert settled is not None and settled.job_id == "seed-1" and settled.supplier == world.addr(lead)
    paid = {job.supplier: job for job in world.market.settled_jobs()}
    r = 2 * TAO
    assert paid[world.addr(second)].gross_units == _expected(r, 9500, 6000)
    assert paid[world.addr(lead)].gross_units == _expected(r, 8000, 3000)
    assert paid[world.addr(third)].gross_units == _expected(r, 6000, 1000)
    assert paid[world.addr(second)].job_id == "seed-1/draw-2" and paid[world.addr(third)].job_id == "seed-1/draw-3"
    total = sum(job.gross_units for job in paid.values())
    assert total <= r and all(job.tax_usd_micro == 0 for job in paid.values())
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == 20 * TAO - total  # the rest went back
    world.ledger.verify()
    assert world.market.status("seed-1") == M.STATUS_SETTLED


def test_below_gate_results_are_junk_and_shares_rescale() -> None:
    world, draw = _task()
    lead, second, third = draw
    for name in (second, third):
        world.market.seed_codeliver(world.delivery(name, "seed-1"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    world.market.seed_coverdict("seed-1", world.addr(second), 7000, H)
    world.market.seed_coverdict("seed-1", world.addr(third), 1000, H)  # below the gate
    world.market.settle("seed-1")
    paid = {job.supplier: job.gross_units for job in world.market.settled_jobs()}
    assert world.addr(third) not in paid
    shares = M.scaled_seed_shares(launch_params().seed_draw_shares_bp, 2)
    assert shares == [6667, 3333]
    assert paid[world.addr(lead)] == _expected(2 * TAO, 9000, 6667)
    assert paid[world.addr(second)] == _expected(2 * TAO, 7000, 3333)
    junk = [item for item in world.market.incidents() if item.kind == M.INCIDENT_JUNK]
    assert [item.member for item in junk] == [world.addr(third)]


def test_a_junk_lead_does_not_block_good_drawn_results() -> None:
    world, draw = _task()
    lead, second, _ = draw
    world.market.seed_codeliver(world.delivery(second, "seed-1"))
    world.market.verdict("seed-1", 2000, M.METHOD_JUDGES, H)  # the lead's result fails the gate
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    world.market.seed_coverdict("seed-1", world.addr(second), 9000, H)
    settled = world.market.settle("seed-1")
    assert settled is not None and settled.supplier == world.addr(second)
    assert settled.gross_units == _expected(2 * TAO, 9000, BP)  # alone: the whole share
    assert any(item.member == world.addr(lead) and item.kind == M.INCIDENT_JUNK for item in world.market.incidents())


def test_no_passing_result_refunds_the_seed_budget() -> None:
    world, draw = _task()
    world.market.seed_codeliver(world.delivery(draw[1], "seed-1"))
    world.market.verdict("seed-1", 1000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    world.market.seed_coverdict("seed-1", world.addr(draw[1]), 0, H)
    assert world.market.settle("seed-1") is None
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == 20 * TAO
    assert world.market.status("seed-1") == M.STATUS_REFUNDED


def test_who_may_deliver_and_be_marked() -> None:
    world, draw = _task()
    lead, second, _ = draw
    with pytest.raises(M.MarketError, match="other than the lead"):
        world.market.seed_codeliver(world.delivery(lead, "seed-1"))
    with pytest.raises(M.MarketError, match="other than the lead"):
        world.market.seed_codeliver(world.delivery("ann", "seed-1"))  # not drawn
    with pytest.raises(M.MarketError, match="not delivered"):
        world.market.seed_coverdict("seed-1", world.addr(second), 9000, H)
    world.market.seed_codeliver(world.delivery(second, "seed-1"))
    with pytest.raises(M.MarketError, match="already"):
        world.market.seed_codeliver(world.delivery(second, "seed-1"))
    world.market.seed_coverdict("seed-1", world.addr(second), 9000, H)
    with pytest.raises(M.MarketError, match="already marked"):
        world.market.seed_coverdict("seed-1", world.addr(second), 9000, H)


def test_a_single_result_keeps_the_v3_path() -> None:
    world, draw = _task()
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    settled = world.market.settle("seed-1")
    assert settled is not None and settled.gross_units == 2 * TAO  # v3: the accepted award


def test_split_settlements_feed_the_epoch_with_unique_ids() -> None:
    world, draw = _task()
    for name in draw[1:]:
        world.market.seed_codeliver(world.delivery(name, "seed-1"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    for name in draw[1:]:
        world.market.seed_coverdict("seed-1", world.addr(name), 8000, H)
    world.market.settle("seed-1")
    registered = {member.uid: member.hotkey for member in world.members}
    registered[9], registered[50] = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
    result = PL.run_epoch(PL.EpochInputs(
        netuid=77, day="2026-11-13", version_key=0, params=launch_params(), members=world.members,
        registered=registered, jobs=world.market.settled_jobs(), treasury_uid=9, burn_uid=50,
        miner_row_usd_micro=500 * 10**6, validation_start_sha256="cd" * 32,
    ))  # fmt: skip
    supplied = {score["hotkey"]: score for score in result.evidence["outputs"]["scores"]}
    for name in draw:
        assert supplied[world.addr(name)]["work_trusted"] != "0", name


def test_settle_split_refusals_in_the_escrow() -> None:
    world, draw = _task()
    ledger = world.ledger
    with pytest.raises(E.EscrowError, match="named twice"):
        ledger.settle_split("seed-1", [(world.addr("bob"), 1), (world.addr("bob"), 1)])
    with pytest.raises(E.EscrowError, match="above zero"):
        ledger.settle_split("seed-1", [(world.addr("bob"), 0)])
    with pytest.raises(E.EscrowError, match="more than the job holds"):
        ledger.settle_split("seed-1", [(world.addr("bob"), 3 * TAO)])
    with pytest.raises(E.EscrowError, match="one to five"):
        ledger.settle_split("seed-1", [(throwaway_keypair().ss58_address, 1) for _ in range(6)])
    world.fund("ann", 100)
    world.trade("ann", "bob", "job-9", 1)  # a paid job is not split
    world.market.post_job(world.job("ann", "job-10", 1))
    with pytest.raises(E.EscrowError, match="only a seeded job"):
        ledger.settle_split("job-10", [(world.addr("bob"), 1)])
