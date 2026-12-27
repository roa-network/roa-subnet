"""Anti-self-dealing rules, proof of work, proof of contribution, and the miner row."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import pytest

from _eco_util import H, make_world
from roa.common.testing import throwaway_keypair
from roa.economy import contribution as C
from roa.economy import selfdeal as D
from roa.economy.market import SettledJob
from roa.economy.oracle import MICRO
from roa.economy.params import launch_params

DAY = "2026-11-13"
USD = MICRO


def sj(world, job_id, buyer, supplier, usd=100, cls="open", quality=10000, day=DAY, credit="same", tax_bp=1000, kind="code.review/1"):
    poster = world.addr(buyer) if buyer in world.keys else buyer
    if cls == "seed":
        poster, credit_to, tax_bp = world.market.desk_address, None, 0
    elif credit == "same":
        credit_to = poster if poster in world.members else None
    else:
        credit_to = None if credit is None else world.addr(credit)
    gross = usd * USD
    return SettledJob(
        job_id=job_id,
        poster=poster,
        credit_to=credit_to,
        supplier=world.addr(supplier),
        demand_class=cls,
        origin="internal" if poster in world.members or cls == "seed" else "external",
        kind=kind,
        check="buyer",
        asset="TAO",
        gross_units=gross * 10**9 // (400 * USD),
        gross_usd_micro=gross,
        tax_usd_micro=gross * tax_bp // 10000,
        quality_bp=quality,
        settled_utc=day + "T12:00:00Z",
        settlement_sha256=H,
    )


def counted_map(counted):
    return {item.job.job_id: (item.supply_usd_micro // USD, item.demand_usd_micro // USD, item.reasons) for item in counted}


# ---------------------------------------------------------------------------
# R1 - R4
# ---------------------------------------------------------------------------


def test_related_parties_count_for_nobody() -> None:
    world = make_world(coldkeys={"bob": "ann"}, groups={"cy": "g", "dee": "g"})
    jobs = [sj(world, "j1", "ann", "bob"), sj(world, "j2", "cy", "dee"), sj(world, "j3", "ann", "ann"), sj(world, "j4", "ann", "cy")]
    out = counted_map(D.count_jobs(jobs, world.members, launch_params()))
    assert out["j1"] == (0, 0, ("R1-related:same-coldkey",))
    assert out["j2"] == (0, 0, ("R1-related:same-operator-group",))
    assert out["j3"] == (0, 0, ("R1-related:same-hotkey",))
    assert out["j4"][0] > 0


def test_a_referrer_related_to_the_supplier_counts_for_nobody() -> None:
    world = make_world(coldkeys={"bob": "ann"}, outsiders=("zed",))
    job = sj(world, "j1", "zed", "bob", credit="ann")
    assert counted_map(D.count_jobs([job], world.members, launch_params()))["j1"][:2] == (0, 0)


def test_funding_trail_between_the_two_sides_counts_for_nobody() -> None:
    world = make_world(outsiders=("zed",))
    ann, bob = world.members.get(world.addr("ann")), world.members.get(world.addr("bob"))
    jobs = [sj(world, "j1", "ann", "bob"), sj(world, "j2", "zed", "cy", credit=None), sj(world, "j3", "ann", "dee")]
    edges = [(bob.coldkey, ann.coldkey), (world.addr("zed"), world.addr("cy"))]
    out = counted_map(D.count_jobs(jobs, world.members, launch_params(), funding_edges=edges))
    assert out["j1"] == (0, 0, ("R2-funding-trail",))  # the supplier's coldkey funded the buyer's coldkey
    assert out["j2"] == (0, 0, ("R2-funding-trail",))  # the outside payer funded the supplier's hotkey
    assert out["j3"][0] > 0


def test_quality_gate_and_rate_ceiling() -> None:
    world = make_world()
    jobs = [
        sj(world, "low", "ann", "bob", quality=4999),  # panel median below 50: zero credit
        sj(world, "ok", "ann", "cy", usd=100, cls="vetted"),
        sj(world, "dear", "ann", "dee", usd=1000, cls="vetted"),
    ]
    out = counted_map(D.count_jobs(jobs, world.members, launch_params(), rate_card={"code.review/1": 100 * USD}))
    assert out["low"] == (0, 0, ("R3-quality-gate",))
    assert out["ok"] == (100, 100, ())
    # an owner ruling (2026-11-16): a job above 3x its category median is now also flagged for the Verifiers;
    # the counted value is unchanged (three times the rate, no more).
    assert out["dear"] == (300, 300, ("R4-rate-ceiling", "F-price-3x-median"))


# ---------------------------------------------------------------------------
# R5 rings
# ---------------------------------------------------------------------------


def no_pair_cap():
    return replace(launch_params(), pair_cap_bp=10000)


def test_two_way_trade_is_netted() -> None:
    world = make_world()
    jobs = [sj(world, "ab", "ann", "bob", usd=100), sj(world, "ba", "bob", "ann", usd=60), sj(world, "ac", "ann", "cy", usd=50)]
    out = counted_map(D.count_jobs(jobs, world.members, no_pair_cap()))
    assert out["ab"] == (40, 40, ("R5-ring",))  # 100 one way, 60 back: 40 is real
    assert out["ba"] == (0, 0, ("R5-ring",))
    assert out["ac"] == (50, 50, ())


def test_three_way_ring_is_netted() -> None:
    world = make_world()
    jobs = [
        sj(world, "ab", "ann", "bob", usd=100),
        sj(world, "bc", "bob", "cy", usd=80),
        sj(world, "ca", "cy", "ann", usd=70),
        sj(world, "ad", "ann", "dee", usd=10),
    ]
    out = counted_map(D.count_jobs(jobs, world.members, no_pair_cap()))
    assert out["ab"][:2] == (30, 30) and out["bc"][:2] == (10, 10) and out["ca"][:2] == (0, 0)
    assert out["ad"] == (10, 10, ())
    two_only = counted_map(D.count_jobs(jobs, world.members, replace(no_pair_cap(), cycle_max_len=2)))
    assert two_only["ab"] == (100, 100, ())


def test_rings_do_not_touch_seeded_or_vetted_demand() -> None:
    world = make_world()
    jobs = [sj(world, "ab", "ann", "bob", usd=100, cls="vetted"), sj(world, "ba", "bob", "ann", usd=100, cls="vetted")]
    out = counted_map(D.count_jobs(jobs, world.members, launch_params()))
    assert out["ab"] == (100, 100, ()) and out["ba"] == (100, 100, ())


def test_ring_netting_is_spread_over_the_jobs_of_the_pair() -> None:
    world = make_world()
    jobs = [sj(world, "ab1", "ann", "bob", usd=60), sj(world, "ab2", "ann", "bob", usd=40), sj(world, "ba", "bob", "ann", usd=50)]
    out = counted_map(D.count_jobs(jobs, world.members, no_pair_cap()))
    assert out["ab1"][:2] == (30, 30) and out["ab2"][:2] == (20, 20) and out["ba"][:2] == (0, 0)


# ---------------------------------------------------------------------------
# R6 one counterparty
# ---------------------------------------------------------------------------


def test_one_counterparty_counts_up_to_a_quarter() -> None:
    world = make_world()
    out = counted_map(D.count_jobs([sj(world, "j1", "ann", "bob", usd=100)], world.members, launch_params()))
    assert out["j1"] == (25, 25, ("R6-one-counterparty",))


def test_four_counterparties_count_in_full() -> None:
    world = make_world(names=("ann", "bob", "cy", "dee", "eve"))
    jobs = [sj(world, f"j{i}", buyer, "eve", usd=100) for i, buyer in enumerate(("ann", "bob", "cy", "dee"))]
    out = counted_map(D.count_jobs(jobs, world.members, launch_params()))
    assert all(out[f"j{i}"][0] == 100 for i in range(4))  # supply side: four buyers, a quarter each
    assert all(out[f"j{i}"][1] == 25 for i in range(4))  # demand side: each buyer has one supplier only


def test_trusted_work_widens_what_open_trade_may_count() -> None:
    world = make_world()
    jobs = [sj(world, "seed", "desk", "bob", usd=300, cls="seed"), sj(world, "open", "ann", "bob", usd=100)]
    out = counted_map(D.count_jobs(jobs, world.members, launch_params()))
    assert out["seed"] == (300, 300, ())
    assert out["open"][0] == 100  # a quarter of 400 is 100: the open job counts in full for the supplier


def test_report_and_suspects() -> None:
    world = make_world(coldkeys={"bob": "ann"})
    jobs = [sj(world, "j1", "ann", "bob"), sj(world, "j2", "cy", "dee", cls="vetted")]
    counted = D.count_jobs(jobs, world.members, launch_params())
    assert [item["job_id"] for item in D.report(counted)] == ["j1"]
    assert D.suspects(counted) == dict(sorted({world.addr("ann"): ["j1"], world.addr("bob"): ["j1"]}.items()))


# ---------------------------------------------------------------------------
# scores
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# the miner row
# ---------------------------------------------------------------------------


CREDIT_DAY = "2026-11-16"  # v3.1: a job settled on DAY is credited when its 72-hour hold ends (CN-MI13)


def shares_for(world, jobs, params=None, standing=None, treasury=True, row_usd=1000 * USD):
    params = params or launch_params()
    counted = D.count_jobs(jobs, world.members, params)
    scores = C.score_members(counted, world.members, params, CREDIT_DAY)
    return C.row_shares(scores, standing or {}, params, has_treasury_uid=treasury, miner_row_usd_micro=row_usd)


def test_the_ceiling_cannot_be_switched_off_or_set_at_one() -> None:
    from roa.common.errors import ConfigError

    for value in (0, 10000, 15000):
        with pytest.raises(ConfigError):
            replace(launch_params(), credit_ceiling_escrow_bp=value)
        with pytest.raises(ConfigError):
            replace(launch_params(), credit_ceiling_burn_bp=value)


def test_member_share_is_published_as_exact_fractions() -> None:
    world = make_world()
    result = shares_for(world, [sj(world, "s1", "desk", "bob", cls="seed")])
    text = result.members[world.addr("bob")].to_dict()
    assert text["uid"] == 2 and "/" in text["share"]
    num, den = text["share"].split("/")
    assert Fraction(int(num), int(den)) == result.members[world.addr("bob")].share
    assert throwaway_keypair().ss58_address not in result.members

